"""Keep receipts in a shared chain that several payments add to at once: `pay(store=...)` and `apay(store=...)`.

A receipt is first sealed onto the newest hash its payment saw. If the chain moved meanwhile, the store relinks it
onto the new newest hash under its own lock. Only hashing happens under the lock; the receipt is signed after the
lock is released, so the lock is held for microseconds however slow the signing key is. A vault countersigns each
receipt only once it is kept. docs/production.md describes the protocol a store implements.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from linkhash.core.chain import GENESIS, LINK_FIELDS, UNSEALED, record_hash
from linkhash.core.signing import achecked_signature, checked_signature

from ..spec.sealing import link, seal
from ._carries_payment import CarriesPayment

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from linkhash.core.signing import RecordSigner

    from ..spec.receipt import Receipt
    from ._call import Call
    from .block._block_state import SettledCountersign
    from .block._payment import Payment
    from .picking._marks import RailsGiven

log = logging.getLogger("linkhash.provo")


@runtime_checkable
class ReceiptStore(Protocol):
    """Where a chain of receipts is kept, for `pay(store=...)` and `apay(store=...)`.

    Each method may block, on a database for example; `apay()` calls them on a thread. For `apay()`, a store may
    also define awaitable twins (`anewest`, `aappend`, `asigned`, `acountersigned`), which are awaited instead.

    A store may also define `beside(receipt_id, values)` (and `abeside`). It is given what was kept outside each
    receipt's hash (`receipt.beside`, such as a salted purpose or an AP2 mandate) once the receipt is kept and
    signed. A failure there is logged and leaves the kept receipt as it is.
    """

    def newest(self) -> str | None:
        """Return the `receiptHash` of the chain's newest receipt, or None for an empty chain."""

    def append(self, link: Callable[[str | None], dict]) -> dict:
        """Keep `link(newest)` as the chain's next receipt and return it.

        Call `link` with the chain's newest `receiptHash` (None when empty) while nothing else appends: one append at
        a time across everything that appends to this chain. A receipt returned without a `signature` is linked
        but not yet signed. Keep it, and anything after it, out of sight until `signed()` gives it signed.

        Args:
            link: Returns the receipt linked after the hash it is given.

        Returns:
            The receipt as kept.
        """
        ...

    def signed(self, receipt: dict) -> None:
        """Replace a receipt `append()` kept unsigned with its signed form, and show it from now on.

        Args:
            receipt: The receipt, signed. Its hash is unchanged.
        """

    def countersigned(self, receipt: dict) -> None:
        """Keep a vault's countersignatures with a kept receipt.

        Countersignatures are outside the receipt's hash, so it is the same receipt.

        Args:
            receipt: The receipt as kept, with countersignatures added.
        """

    # beside(receipt_id, values) is optional, so it isn't part of the protocol's isinstance() check.


class ReceiptNotKept(CarriesPayment):
    """Raised when the store couldn't keep a receipt, or kept it but couldn't mark it signed.

    The payment itself stands and is on `e.payment`; the cause says what failed. A receipt kept unsigned can be
    signed later with the same key: its hash, and what follows it, stay valid.
    """


# Inside pay(store=...): the vault countersignature requests to make once each receipt is kept, by receipt id
_asks: contextvars.ContextVar[dict | None] = contextvars.ContextVar("provo_countersign_once_kept", default=None)


def deferred(receipt_id: str, ask: SettledCountersign) -> bool:
    """Defer a countersignature request until the receipt is kept. True inside `pay(store=...)`, else False."""
    asks = _asks.get()
    if asks is None:
        return False
    asks[receipt_id] = ask
    return True


# Inside apay(): receipts a block linked and hashed but didn't sign, with their signers, by receipt id. A block ends
# in code that can't await, and a remote key (a vault, a KMS) may be slow, so apay() awaits each signature after the
# block ends, before the receipt is kept, countersigned or returned.
_unsigned: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "provo_signed_once_the_block_ends", default=None
)


def sealed(body: dict, prev_hash: str | None, signer: RecordSigner) -> dict:
    """Seal a receipt; inside `apay()`, link and hash it and leave the signature to be awaited later."""
    later = _unsigned.get()
    if later is None:
        return seal(body, prev_hash, signer)
    linked = link(body, prev_hash, signer)
    later[linked["receiptId"]] = signer
    return linked


@contextmanager
def signed_later() -> Iterator[dict]:
    later: dict = {}
    token = _unsigned.set(later)
    try:
        yield later
    finally:
        _unsigned.reset(token)


async def asigned(payment: Payment | None, later: dict) -> None:
    """Sign, awaiting each signer, the payment's receipts its block left unsigned, and put them on the payment."""
    if payment is None or not payment.receipts or not later:
        return
    kept = []
    for receipt in payment.receipts:
        made = receipt.to_dict()
        signer = later.pop(made["receiptId"], None)
        if signer is None or "signature" in made:
            kept.append(receipt)
        else:
            kept.append(receipt.replaced(await _asigned(made, signer)))
    _replace(payment, kept)


@contextmanager
def asks_held() -> Iterator[dict]:
    asks: dict = {}
    token = _asks.set(asks)
    try:
        yield asks
    finally:
        _asks.reset(token)


def checked_store(
    store: ReceiptStore | None, prev_hash: object, unset: object, rails: RailsGiven
) -> RecordSigner | None:
    """Check that exactly one of `store` and `prev_hash` was given; return the signer to reseal with, if a store."""
    if store is None:
        if prev_hash is unset:
            raise TypeError(
                "pay() and apay() take prev_hash (your newest receipt's hash; None starts a chain), or store=…"
            )
        return None
    if prev_hash is not unset:
        raise ValueError(
            "give prev_hash or store, not both: with a store, its newest receipt is what a payment links to"
        )
    if not isinstance(store, ReceiptStore):
        raise TypeError("store: a ReceiptStore (newest(), append(link), signed(receipt), countersigned(receipt))")
    signer = getattr(rails, "signer", None)
    if signer is None:
        raise ValueError(
            "pay(store=…) takes rails from provo.setup(): its receipt key seals a receipt again when the chain moved"
        )
    return signer


def _linking(receipt: dict, signer: RecordSigner) -> Callable[[str | None], dict]:
    """Return the function the store calls with its newest hash.

    It returns the receipt unchanged if it already links there, else relinked onto that hash, hashed and unsigned.
    """
    named = (receipt.get("agent") or {}).get("keyFingerprint")
    if named is not None and named != signer.fingerprint:
        raise ValueError("the receipt names a different key than its signer's (agent.keyFingerprint)")

    def onto(newest: str | None) -> dict:
        if receipt.get("prevReceiptHash") == (newest or GENESIS):
            return receipt
        linked = {k: v for k, v in receipt.items() if k not in LINK_FIELDS and k not in UNSEALED}
        linked["prevReceiptHash"] = newest or GENESIS
        linked["receiptHash"] = record_hash(linked)
        return linked

    return onto


async def _asigned(linked: dict, signer: RecordSigner) -> dict:
    return {**linked, "signature": await achecked_signature(signer, linked["receiptHash"].encode("utf-8"))}


async def _awaited(store: ReceiptStore, name: str, *given: object) -> Any:
    """Call a store method from asyncio: its awaitable `a`-twin if it has one, else the method on a thread."""
    twin = getattr(store, "a" + name, None)
    if twin is not None:
        return await twin(*given)
    return await asyncio.to_thread(getattr(store, name), *given)


async def anewest(store: ReceiptStore) -> str | None:
    return await _awaited(store, "newest")


def _signed(linked: dict, signer: RecordSigner) -> dict:
    return {**linked, "signature": checked_signature(signer, linked["receiptHash"].encode("utf-8"))}


def keep(payment: Payment | None, store: ReceiptStore, signer: RecordSigner | None, asks: dict) -> None:
    """Keep each of the payment's receipts in order, then have its vault countersign it, and update the payment."""
    if payment is None or not payment.receipts:
        return
    assert signer is not None  # with a store, checked_store() gave its signer
    kept = []
    for receipt in payment.receipts:
        made = receipt.to_dict()
        try:
            sealed = store.append(_linking(made, signer))
            if "signature" not in sealed:  # relinked: sign it now that the store's lock is released
                sealed = _signed(sealed, signer)
                store.signed(sealed)
        except Exception as e:
            raise _not_kept(payment, e) from e
        _beside_kept(store, receipt)
        ask = asks.pop(made["receiptId"], None)
        added = ask.ask(sealed) if ask is not None else None
        if added:
            store.countersigned(added)
            sealed = added
        kept.append(receipt.replaced(sealed))
    _replace(payment, kept)


async def akeep(payment: Payment | None, store: ReceiptStore, signer: RecordSigner | None, asks: dict) -> None:
    """Do what `keep()` does from asyncio, awaiting the store, the receipt key and the vault."""
    if payment is None or not payment.receipts:
        return
    assert signer is not None  # with a store, checked_store() gave its signer
    kept = []
    for receipt in payment.receipts:
        made = receipt.to_dict()
        try:
            kept_as = await _awaited(store, "append", _linking(made, signer))
            if "signature" not in kept_as:  # relinked: sign it now that the store's lock is released
                kept_as = await _asigned(kept_as, signer)
                await _awaited(store, "signed", kept_as)
        except Exception as e:
            raise _not_kept(payment, e) from e
        await _abeside_kept(store, receipt)
        ask = asks.pop(made["receiptId"], None)
        added = await _asked(ask, kept_as)
        if added:
            await _awaited(store, "countersigned", added)
            kept_as = added
        kept.append(receipt.replaced(kept_as))
    _replace(payment, kept)


async def afinished(
    payment: Payment | None, store: ReceiptStore | None, signer: RecordSigner | None, asks: dict, unsigned: dict
) -> None:
    """Finish a payment after its block ends: sign its receipts, keep them (with a store), then countersign them.

    Runs to the end even if the caller's task is canceled meanwhile (a timeout around `apay()`); the cancellation is
    raised once it is done, and any error from finishing is then logged.
    """
    finishing = asyncio.ensure_future(_afinished(payment, store, signer, asks, unsigned))
    stopped = None
    while not finishing.done():
        try:
            await asyncio.shield(finishing)
        except asyncio.CancelledError as e:
            if finishing.cancelled():  # the loop itself is closing, so nothing more can be awaited
                raise
            stopped = stopped or e  # the caller's task was canceled: raised below, once the receipts are finished
        except Exception:  # finishing failed: its exception is read below
            break
    if stopped is None:
        return finishing.result()
    if not finishing.cancelled() and finishing.exception() is not None:
        log.error("couldn't finish the receipts of a canceled payment", exc_info=finishing.exception())
    raise stopped


async def _afinished(
    payment: Payment | None, store: ReceiptStore | None, signer: RecordSigner | None, asks: dict, unsigned: dict
) -> None:
    await asigned(payment, unsigned)
    if store is None:
        await acountersigned(payment, asks)
    else:
        await akeep(payment, store, signer, asks)


def stopped_with(call: Call) -> Payment | None:
    """Return what a `pay()` or `apay()` call had made when stopped from outside (task canceled, Ctrl-C).

    Every receipt its blocks made, oldest first, is put on the last block's Payment. None when it made none.
    """
    made, seen = [], set()
    for p in call.made:
        for receipt in p.receipts:
            if receipt.receipt_id not in seen:
                seen.add(receipt.receipt_id)
                made.append(receipt)
    if not made:
        return None
    last = call.made[-1]
    last.receipts, last.receipt = made, made[-1]
    return last


def ended_with(call: Call, error: Exception) -> Payment | None:
    """Return what a `pay()` or `apay()` call had made when `error` ended it: the payment a refusal of this call's
    carries, else every receipt its blocks made.

    What the error carries is taken only when it is this call's. The same error object may be raised again by a later
    call, still carrying an earlier one's payment, and an app's own error may have a `payment` of its own."""
    carried = getattr(error, "payment", None)
    return carried if any(carried is p for p in call.made) else stopped_with(call)


@contextmanager
def carried_by_its_error(call: Call) -> Iterator[None]:
    """Put the receipts a `pay()` or `apay()` call has made on the error that ends it, as `error.payment`.

    A refusal carries its payment already. Any other error (a card's issuer that can't be reached when its turn comes,
    say) would lose the receipts of the options tried before it, which are signed and part of the chain."""
    from .block._payment import Payment

    try:
        yield
    except Exception as e:
        made, carried = ended_with(call, e), getattr(e, "payment", None)
        left_behind = isinstance(carried, Payment) and not call.made_within(carried)  # by an earlier call
        if made is not carried and (made is not None or left_behind):
            with contextlib.suppress(AttributeError):  # an error that takes no attributes
                e.payment = made  # pyright: ignore[reportAttributeAccessIssue]
        raise


def keep_stopped(call: Call, store: ReceiptStore, signer: RecordSigner | None, asks: dict) -> None:
    """Keep and countersign what a stopped `pay()` call made so far.

    Never raises (failures are logged), so the caller sees what stopped the call.
    """
    try:
        keep(stopped_with(call), store, signer, asks)
    except Exception:
        log.exception("couldn't keep the receipts of a payment that was stopped")


async def afinished_stopped(
    call: Call, store: ReceiptStore | None, signer: RecordSigner | None, asks: dict, unsigned: dict
) -> None:
    """Sign, keep and countersign what a stopped `apay()` call made so far.

    Never raises (failures are logged), so the caller sees what stopped the call.
    """
    try:
        await afinished(stopped_with(call), store, signer, asks, unsigned)
    except asyncio.CancelledError:  # canceled again meanwhile; the first cancellation is the one raised
        pass
    except Exception:
        log.exception("couldn't finish the receipts of a payment that was stopped")


async def acountersigned(payment: Payment | None, asks: dict) -> None:
    """With no store, have the vault countersign each receipt of an `apay()` payment after its block ends."""
    if payment is None or not payment.receipts or not asks:
        return
    kept = []
    for receipt in payment.receipts:
        made = receipt.to_dict()
        try:
            added = await _asked(asks.pop(made["receiptId"], None), made)
        except Exception:
            log.exception("couldn't ask the vault to countersign receipt %s", made.get("receiptId"))
            added = None
        kept.append(receipt.replaced(added) if added else receipt)
    _replace(payment, kept)


async def _asked(ask: SettledCountersign | None, sealed: dict) -> dict | None:
    """Return a vault's countersignature on a receipt, awaited."""
    return None if ask is None else await ask.aask(sealed)


def _beside_kept(store: ReceiptStore, receipt: Receipt) -> None:
    """Give the store's `beside()`, if it has one, what is kept outside the receipt's hash. Never raises."""
    values = receipt.beside
    if not values or (beside := getattr(store, "beside", None)) is None:
        return
    try:
        beside(receipt.receipt_id, values)
    except Exception:
        log.exception("the store didn't keep what is beside receipt %s: it stays on the Receipt", receipt.receipt_id)


async def _abeside_kept(store: ReceiptStore, receipt: Receipt) -> None:
    """Do what `_beside_kept()` does from asyncio."""
    values = receipt.beside
    if not values or (getattr(store, "abeside", None) is None and getattr(store, "beside", None) is None):
        return
    try:
        await _awaited(store, "beside", receipt.receipt_id, values)
    except Exception:
        log.exception("the store didn't keep what is beside receipt %s: it stays on the Receipt", receipt.receipt_id)


def _not_kept(payment: Payment, cause: Exception) -> ReceiptNotKept:
    return ReceiptNotKept(f"the store didn't keep a receipt: {type(cause).__name__}: {cause}", payment=payment)


def _replace(payment: Payment, kept: list[Receipt]) -> None:
    last = payment.receipt.receipt_id if payment.receipt is not None else None
    payment.receipts[:] = kept
    payment.receipt = next((r for r in kept if r.receipt_id == last), kept[-1]) if last else None
