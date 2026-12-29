"""Check settled receipts against the blockchain they name.

For each settled receipt, ask the network's node whether its transaction happened and moved what the receipt says:
that token, from that payer, to that payee, that amount. EVM chains (x402, MPP on Tempo, UCP paid with an x402
authorization) are read through JSON-RPC Transfer events, Solana through token balance changes, and TON through
toncenter's v3 API. Opt-in: `verify()` stays offline unless you give RPC endpoints.
"""

from __future__ import annotations

import re
import time
from contextlib import suppress
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING, Any

from linkhash.core.errors import LinkHashError
from linkhash.core.parse import dict_at, parse_record
from linkhash.core.times import parse_rfc3339

from ..spec._holds import moved_though_failed
from ..spec.models import EXACT
from ..spec.receipt import as_dict
from . import _evm as evm
from ._install import pip
from ._jsonrpc import RpcError, json_rpc, toncenter_get

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from web3 import Web3

    from ..spec.receipt import Receipt

# keccak256("Transfer(address,address,uint256)"): the event every ERC-20 (and TIP-20) token emits
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
# A transaction a node says it doesn't know is asked for again before it's called missing. Public RPCs are often
# several nodes behind one URL, not all in sync.
NOT_FOUND_RETRIES = (1.0, 2.0, 4.0)  # seconds to wait before each new try


def _found[T](lookup: Callable[[], T]) -> T:
    """Call `lookup()`, retrying after each NOT_FOUND_RETRIES wait while it finds nothing."""
    answer = lookup()
    for wait in NOT_FOUND_RETRIES:
        if answer:
            break
        time.sleep(wait)
        answer = lookup()
    return answer


class ChainUnreachable(LinkHashError):
    """Raised when the RPC endpoint didn't answer, so nothing can be said about the receipt yet."""


@dataclass(frozen=True, kw_only=True)
class OnChainReport:
    """What `check_on_chain()` found.

    Attributes:
        confirmed: Ids of receipts the chain backs.
        mismatched: `(receipt id, reason)` for each receipt the chain contradicts.
        unchecked: `(receipt id, reason)` for each settled receipt that couldn't be checked: no RPC for its
            network, a rail that doesn't settle on a chain, or an endpoint that didn't answer. Not failures, but
            worth reading.
        unanswered: Ids of the receipts whose endpoint didn't answer, or whose check needs a package that isn't
            installed: unchecked ones, and open ones whose wallet couldn't be listed. Ask about them again later.
        unrecognized: Outgoing transfers from the receipts' paying wallets, within the span the receipts cover, that
            no receipt names, each as `{network, payer, token, tx, to, amount}`. Something to explain (a payment
            made outside Provo, one interrupted before its receipt, the owner moving funds), not a failure.
        unscanned: `(wallet, reason)` for each wallet whose transfers couldn't be listed.
    """

    confirmed: list[str] = field(default_factory=list)
    mismatched: list[tuple[str, str]] = field(default_factory=list)
    unchecked: list[tuple[str, str]] = field(default_factory=list)
    unanswered: list[str] = field(default_factory=list)
    unrecognized: list[dict] = field(default_factory=list)
    unscanned: list[tuple[str, str]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """True when no receipt mismatched. Unchecked receipts don't count against it."""
        return not self.mismatched


def transfer_of(r: dict) -> dict | None:
    """Return the on-chain transfer a settled receipt claims, or None if it names none.

    The transfer is a dict with `network`, `tx`, `token`, `to`, `payer` and `amount` (UCP adds the authorization's
    `nonce`, `validBefore` and `method`, with no `tx`).
    """
    found = _recorded(r)
    if found is None or not (found["tx"] or found.get("nonce")) or not found["to"] or found["amount"] is None:
        return None
    if not found.get("nonce"):
        return found
    if found["method"] == "permit2" and re.fullmatch("0x[0-9a-fA-F]{1,64}", found["nonce"]):
        found["nonce"] = str(int(found["nonce"], 16))  # a number, which some clients write in hex
    return found if _searchable(found) else None


_MOST_DIGITS = 78  # of a uint256, the most a token's amount can be


def _searchable(found: dict) -> bool:
    """Whether a signed authorization can be looked for by its nonce: 32 bytes, or a number for Permit2."""
    nonce = "[0-9]{1,78}" if found["method"] == "permit2" else "(0x)?[0-9a-fA-F]{64}"
    addresses = (found["token"], found["to"], found["payer"])
    return bool(re.fullmatch(nonce, found["nonce"])) and all(
        re.fullmatch("0x[0-9a-fA-F]{40}", a or "") for a in addresses
    )


def _read_from(reader: Callable[[dict], dict | None], r: dict) -> dict | None:
    """Read a receipt's transfer, or None when it holds a number too long to write out (only a dict can)."""
    try:
        return reader(r)
    except ValueError:
        return None


def _recorded(r: dict) -> dict | None:
    """Return what a receipt records of its transfer, settled or not, or None when it isn't one this reads: the
    network and the token are there, the rest may be None."""
    d = dict_at(r, "railDetail")
    rail = d.get("rail")
    if rail == "x402":  # EVM, Solana and TON alike
        from ..rails.x402 import caip2

        found = {
            "network": caip2(d.get("network")),  # a v1 receipt names "base-sepolia"
            "tx": r.get("railReference"),
            "token": d.get("asset"),
            "to": d.get("payTo"),
            "payer": d.get("payer"),
            "amount": _settled_atomic(r, d.get("amountAtomic")),  # upto: what settled, not the signed most
        }
    elif rail == "ucp" and d.get("x402Nonce"):  # a signed x402 authorization; its transaction is found by nonce
        found = {
            "network": d.get("x402Network"),
            "tx": None,
            "token": d.get("x402Asset"),
            "to": d.get("x402PayTo"),
            "payer": d.get("x402Payer"),
            "amount": d.get("x402AmountAtomic"),
            "nonce": d.get("x402Nonce"),
            "validBefore": d.get("x402ValidBefore"),  # a Permit2 credential's deadline
            "method": d.get("x402TransferMethod") or "eip3009",
        }
    elif rail == "mpp":
        chain = d.get("chainId")
        found = {
            "network": dict_at(r, "offer").get("network") or (f"tempo:{chain}" if chain else None),
            "tx": d.get("txHash") or r.get("railReference"),
            "token": d.get("currency") or d.get("asset"),
            "to": d.get("recipient") or d.get("payTo"),
            "payer": d.get("payer"),
            "amount": d.get("amountAtomic"),
        }
    else:
        return None
    network = str(found["network"] or "")
    if not _readable(found):
        return None
    return found if network.startswith(("eip155:", "tempo:", "solana:", "tvm:")) and found["token"] else None


def _readable(found: dict) -> bool:
    """Whether each of its fields is of its kind: a receipt from a file may hold anything."""
    texts = all(isinstance(found.get(k), str | None) for k in ("tx", "token", "to", "payer", "nonce"))
    numbers = [str(n) for k in ("amount", "validBefore") if (n := found.get(k)) is not None]
    return texts and all(n == "?" or (n.isascii() and n.isdecimal()) for n in numbers)


def _settled_atomic(r: dict, signed: Any) -> str | None:
    """Return what `amountSettled` says moved, in the token's smallest unit.

    The offer's amount corresponds to the signed atomic amount, which gives the scale (an `upto` payment may settle
    less than it signed). Returns `"?"` when the result isn't a whole number of units, and the signed amount when
    the receipt has no `amountSettled` or offer amount.
    """
    settled, offered = dict_at(r, "amountSettled").get("amount"), dict_at(dict_at(r, "offer"), "amount").get("amount")
    if settled is None or offered is None or signed is None:
        return signed
    if len(str(signed)) > _MOST_DIGITS:  # more than any token has
        return "?"
    try:
        settled, offered, atomic = Decimal(str(settled)), Decimal(str(offered)), Decimal(int(signed))
    except (TypeError, ValueError, ArithmeticError):
        return None
    if not (settled.is_finite() and offered.is_finite()) or offered <= 0:
        return None
    with localcontext(EXACT):
        try:
            moved = settled * atomic / offered
            return str(int(moved)) if moved == moved.to_integral_value() else "?"
        except (ArithmeticError, ValueError):  # more than any token has
            return "?"


def check_on_chain(
    receipts: Iterable[Receipt | dict | str | bytes | bytearray],
    *,
    rpc: dict,
    toncenter_api_key: str | None = None,
    scan_wallets: bool = True,
    log_window_blocks: int = 100,
    progress: Callable[[dict], object] | None = None,
) -> OnChainReport:
    """Check each settled receipt against the blockchain its payment settled on.

    Asks the network's node whether the transaction the receipt names succeeded and moved the receipt's amount of
    its token from its payer to its payee. Supports EVM chains (x402, MPP on Tempo, UCP paid with an x402
    authorization), Solana and TON. Receipts on other rails, or on networks with no RPC given, are listed as
    unchecked.

    Args:
        receipts: The receipts, as `Receipt` objects, dicts or JSON.
        rpc: Each network's endpoint, keyed by the network as the receipt names it. For example
            `{"eip155:84532": "https://sepolia.base.org"}`, a Solana JSON-RPC URL for `"solana:<genesis hash>"`,
            or toncenter's v3 API for `"tvm:-3"`.
        toncenter_api_key: Your toncenter key, if you have one. Without it, toncenter rate-limits.
        scan_wallets: Also list each paying wallet's outgoing transfers of the receipts' tokens, over the span the
            receipts cover, and report those no receipt names. The span, and the cost, follow the receipts you
            pass, so pass only those you mean to check.
        log_window_blocks: On EVM, how many blocks each Transfer-event request covers. Public nodes cap it (Base
            Sepolia at 100), so a long span on a public node is slow.
        progress: Called with a dict as the check goes, for a display. For each settled receipt:
            `{"receiptId", "result", "why"}`, the result being `confirmed`, `mismatched` or `unchecked`. For each
            wallet: `{"wallet", "result": "scanning"}`, then `{"wallet", "result": "scanned", "unrecognized": n}`
            or `{"wallet", "result": "unscanned", "why"}`.

    Returns:
        The report.

    Raises:
        ImportError: A package a check needs isn't installed. Not raised when another receipt mismatched: that one
            is reported, and those not checked are in `unanswered`.
    """
    checking = _Checking(rpc, toncenter_api_key, progress)
    for r in receipts:
        checking.receipt(r)
    if scan_wallets:
        checking.scan(log_window_blocks)
    if checking.missing is not None and not checking.report.mismatched:
        raise checking.missing  # a check that couldn't run must never look like one that passed
    return checking.report


_MAY_HAVE_MOVED = ("escrowed", "pending", "settlement_unknown")


class _Checking:
    """One run of `check_on_chain()`: the report so far, and the transactions each paying wallet's receipts name."""

    def __init__(self, rpc: dict, toncenter_api_key: str | None, progress: Callable[[dict], object] | None) -> None:
        self.report = OnChainReport()
        self.rpc, self.toncenter_api_key, self.progress = rpc, toncenter_api_key, progress
        self.wallets: dict[tuple, dict] = {}  # (network, payer, token) -> {"known": transactions or traces, "times"}
        self.resolved: set[tuple] = set()  # the open receipts that later ones resolve, as (rail, id)
        self.missing: ImportError | None = None  # the first package a check needed and didn't find
        self.named: set[str] = set()  # the transactions open and escrowed receipts name: a channel's deposit, say

    def tell(self, **step: object) -> None:
        if self.progress is not None:
            self.progress(step)

    def result(self, rid: Any, kind: str, why: str | None = None) -> None:
        if kind == "confirmed":
            self.report.confirmed.append(rid)
        else:
            getattr(self.report, kind).append((rid, why))
        self.tell(receiptId=rid, result=kind, why=why)

    def receipt(self, given: Receipt | dict | str | bytes | bytearray) -> None:
        """Check one receipt against its network's node, if it settled. One that can't be read never stops the rest."""
        r = self._read(given)
        if r is None:
            return
        detail = dict_at(r, "railDetail")
        if isinstance(detail.get("resolvesReceiptId"), str):
            self.resolved.add((str(detail.get("rail")), detail["resolvesReceiptId"]))
        status = dict_at(r, "outcome").get("status")
        if status != "settled":
            if status in _MAY_HAVE_MOVED or moved_though_failed(r):  # another says nothing moved: it names no transfer
                self._open(r)
            return
        rid = r.get("receiptId")
        if isinstance(r.get("railReference"), str):
            self.named.add(r["railReference"])
        t = _read_from(transfer_of, r)
        if t is None:
            rail = dict_at(r, "railDetail").get("rail")
            self.result(rid, "unchecked", f"{rail}: its receipt names no transfer on a chain this reads")
            return
        url = self.rpc.get(t["network"])
        if not url:
            self.result(rid, "unchecked", f"no RPC given for {t['network']}")
            return
        if t.get("payer"):  # the wallet scan knows this transaction even if it can't be checked now
            self._wallet(t, url, r)["known"].update(x for x in (t.get("tx"), t.get("trace")) if x)
        if t["amount"] == "?" or len(str(t["amount"])) > _MOST_DIGITS:
            why = "on-chain: its amount isn't a whole number of the token's units, or is more than any token has"
            self._account(r, t, "its receipt's amount is wrong")
            self.result(rid, "mismatched", why)
            return
        try:
            if not t["tx"]:  # named by its authorization, not its transaction, so find the transaction first
                t["tx"], problem = _asked(lambda: _by_nonce(url, t, r))
                if problem:
                    self.result(rid, "mismatched", f"on-chain: {problem}")
                    return
            problem = _asked(lambda: self._transfer_problem(url, t))
        except (ChainUnreachable, ImportError) as e:
            self._unanswered(r, t, e)
            return
        if problem:
            self.result(rid, "mismatched", f"on-chain: {problem}")
        else:
            self.result(rid, "confirmed")
        if t.get("payer"):  # a transaction found by nonce is now known too
            self.wallets[_wallet_key(t)]["known"].update(x for x in (t.get("tx"), t.get("trace")) if x)

    def _missing(self, e: Exception) -> None:
        if self.missing is None and isinstance(e, ImportError):
            self.missing = e

    def _unanswered(self, r: dict, t: dict, e: Exception) -> None:
        """Report a settled receipt whose node couldn't be asked."""
        rid = r.get("receiptId")
        self._missing(e)
        self.report.unanswered.append(str(rid))
        self._account(r, t, str(e))
        self.result(rid, "unchecked", f"{t['network']}: {e}")

    def _account(self, r: dict, t: dict, why: str) -> None:
        """Take the transfer of a receipt that wasn't confirmed as accounted for. When what its wallet's list knows it
        by isn't known, that list can't tell it from a stranger's, so it isn't read."""
        if not t.get("payer"):
            return
        wallet, tvm = self.wallets[_wallet_key(t)], t["network"].startswith("tvm:")
        if found := t.get("trace") if tvm else t["tx"]:  # TON's transfers are known by their trace
            wallet["known"].add(found)
            return
        one = (str(dict_at(r, "railDetail").get("rail")), str(r.get("receiptId")))
        wallet["untraced"][one] = f"which transfer a payment made couldn't be read: {why}"

    def _open(self, r: dict) -> None:
        """Take what an open payment's receipt names as accounted for, and have its wallet listed, so that a transfer
        the receipt can't name shows."""
        named = (r.get("railReference"), dict_at(r, "railDetail").get("txHash"))
        self.named.update(tx for tx in named if isinstance(tx, str))
        t = _read_from(_recorded, r)
        if t is None or not t["payer"]:
            return
        url = self.rpc.get(t["network"])
        if not url:
            return
        w = self._wallet(t, url, r)
        w["open"].append((str(dict_at(r, "railDetail").get("rail")), str(r.get("receiptId"))))
        if t["network"].startswith("tvm:") and isinstance(t["tx"], str):  # TON's transfers are known by their trace
            try:
                traces = _asked(lambda: _tvm_traces(url, t["tx"], self.toncenter_api_key))
                why = "toncenter doesn't know its transaction"
            except ChainUnreachable as e:
                traces, why = [], str(e)
            self.named.update(traces)
            if not traces:
                w["untraced"][w["open"][-1]] = f"which transfer an open payment made couldn't be read: {why}"

    def _wallet(self, t: dict, url: str, r: dict) -> dict:
        """The paying wallet of a receipt's transfer, to list its transfers over a span that covers this receipt."""
        new = {
            "known": set(),
            "times": [],
            "open": [],
            "untraced": {},
            "url": url,
            "payer": t["payer"],
            "token": t["token"],
        }
        w = self.wallets.setdefault(_wallet_key(t), new)
        w["times"].append(dict_at(r, "timestamps").get("createdAt"))
        return w

    def _read(self, r: Receipt | dict | str | bytes | bytearray) -> dict | None:
        """Return the receipt as a dict, or None (reported as unchecked) when it can't be read."""
        if isinstance(r, (str, bytes, bytearray)):
            try:
                return parse_record(r)  # strict: a duplicate key could show a value other than the one signed
            except ValueError as e:
                self.result(None, "unchecked", f"unreadable receipt ({e})")
                return None
        read = as_dict(r)
        if not isinstance(read, dict):
            self.result(None, "unchecked", "not a receipt")
            return None
        return read

    def _transfer_problem(self, url: str, t: dict) -> str | None:
        """Return what is wrong with the transfer according to the network's node, or None."""
        if t["network"].startswith("solana:"):
            return _svm_transfer(url, t)
        if t["network"].startswith("tvm:"):
            return _tvm_transfer(url, t, self.toncenter_api_key)
        return _evm_transfer(url, t)

    def scan(self, log_window_blocks: int) -> None:
        """List each paying wallet's outgoing transfers in the receipts' span and report those no receipt names."""
        for (network, _, _), w in self.wallets.items():
            payer, token = w["payer"], w["token"]
            span = _span(w["times"])
            if span is None:
                continue
            wallet = f"{payer} on {network}"
            self.tell(wallet=wallet, result="scanning")
            try:
                if untraced := [why for one, why in w["untraced"].items() if one not in self.resolved]:
                    raise ChainUnreachable(untraced[0])
                ask = (network, w["url"], payer, token, span, log_window_blocks)
                moved = _asked(lambda ask=ask: self._outgoing(*ask))
            except (ChainUnreachable, ImportError) as e:
                self._missing(e)
                self.report.unscanned.append((wallet, str(e)))
                self.report.unanswered.extend(one[1] for one in w["open"] if one not in self.resolved)
                self.tell(wallet=wallet, result="unscanned", why=str(e))
                continue
            before = len(self.report.unrecognized)
            known = w["known"] | self.named
            for m in moved:
                if m["tx"] not in known and m.get("trace") not in known:
                    self.report.unrecognized.append({"network": network, "payer": payer, "token": token, **m})
            self.tell(wallet=wallet, result="scanned", unrecognized=len(self.report.unrecognized) - before)

    def _outgoing(
        self, network: str, url: str, payer: str, token: str, span: tuple[int, int], window: int
    ) -> list[dict]:
        if network.startswith("solana:"):
            return _svm_outgoing(url, payer, token, *span)
        if network.startswith("tvm:"):
            return _tvm_outgoing(url, payer, token, *span, self.toncenter_api_key)
        return _evm_outgoing(url, network, payer, token, *span, window)


TON_SCAN_PAGE, TON_SCAN_PAGES = 256, 40  # toncenter's page; up to about 10,000 transfers


MARGIN = 120  # seconds around the receipts' span: clocks differ, and settling takes a moment
SETTLE = 600  # after the last receipt: a payment settles after its receipt was made


def _wallet_key(t: dict) -> tuple[str, str, str]:
    """(network, payer, token), an EVM address in one letter case: two sellers may write one token differently."""
    if t["network"].startswith("solana:"):  # whose addresses differ by case
        return t["network"], t["payer"], t["token"]
    return t["network"], t["payer"].lower(), t["token"].lower()


def _span(times: Iterable[Any]) -> tuple[int, int] | None:
    ts = []
    for t in times:
        with suppress(TypeError, ValueError):  # verify() reports a time that isn't one
            ts.append(parse_rfc3339(t).timestamp())
    return (int(min(ts)) - MARGIN, int(max(ts)) + SETTLE) if ts else None


def _evm_outgoing(url: str, network: str, payer: str, token: str, start: int, end: int, window: int) -> list[dict]:
    """Return the wallet's Transfer events of the token between two times (seconds), window by window."""
    try:
        from ..rails.x402 import LookupUnavailable
        from ..rails.x402._lookups import block_at, evm_read
    except ImportError as e:  # pragma: no cover
        raise ChainUnreachable(str(e)) from e
    try:
        w3 = evm.node(url)
        latest = int(evm_read("eth_blockNumber", lambda: w3.eth.block_number))
        frm, to = block_at(w3, start, latest), block_at(w3, end, latest)
        moved = []
        for lo in range(frm, to + 1, max(window, 1)):
            hi = min(lo + max(window, 1) - 1, to)
            filt = {"address": evm.address(token), "topics": [TRANSFER, _word(payer)], "fromBlock": lo, "toBlock": hi}
            # web3 types a topic as its HexStr, which a hex string is
            for log in evm_read("eth_getLogs", lambda q=filt: w3.eth.get_logs(q)) or []:  # pyright: ignore[reportArgumentType]
                to_word = evm.hex0x(log["topics"][2])
                moved.append(
                    {
                        "tx": evm.hex0x(log["transactionHash"]),
                        "to": "0x" + to_word[-40:],
                        "amount": str(evm.uint(log.get("data"))),
                    }
                )
        return moved
    except (LookupUnavailable, OSError, ValueError, KeyError) as e:
        raise ChainUnreachable(f"couldn't list the wallet's transfers ({type(e).__name__}: {e})") from e


def _word(address: str) -> str:
    return "0x" + address.lower().removeprefix("0x").rjust(64, "0")


def _svm_outgoing(url: str, payer: str, mint: str, start: int, end: int) -> list[dict]:
    """Return the wallet's transactions between two times that took the token out of it."""
    moved, before = [], None
    while True:
        opts = {"limit": 1000, "commitment": "confirmed", **({"before": before} if before else {})}
        page = _rpc(url, "getSignaturesForAddress", [payer, opts]) or []
        for s in page:
            at = s.get("blockTime")  # None: too new to have one; pages run newest first, so it's in the span
            if at is not None and at < start:
                return moved
            if (at is not None and at > end) or s.get("err") is not None:
                continue
            tx = _rpc(
                url,
                "getTransaction",
                [
                    s["signature"],
                    {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0, "commitment": "confirmed"},
                ],
            )
            meta = (tx or {}).get("meta") or {}
            delta: dict[str, int] = {}
            for sign, key in ((-1, "preTokenBalances"), (1, "postTokenBalances")):
                for b in meta.get(key) or []:
                    if b.get("mint") == mint:
                        delta[b.get("owner")] = delta.get(b.get("owner"), 0) + sign * int(
                            (b.get("uiTokenAmount") or {}).get("amount") or 0
                        )
            if delta.get(payer, 0) < 0:
                to = next((o for o, d in delta.items() if d > 0), None)
                moved.append({"tx": _id(s["signature"]), "to": to, "amount": str(-delta[payer])})
        if len(page) < 1000:
            return moved
        before = page[-1]["signature"]


def _tvm_traces(base: str, tx: str, api_key: str | None) -> list[str]:
    found = _toncenter(base, "/transactions", {"hash": tx}, api_key).get("transactions") or []
    return [x["trace_id"] for x in found if isinstance(x.get("trace_id"), str)]


def _tvm_outgoing(base: str, payer: str, jetton: str, start: int, end: int, api_key: str | None) -> list[dict]:
    """Return the wallet's outgoing transfers of the jetton between two times, from toncenter."""
    return [
        {
            "tx": _id(x.get("transaction_hash")),
            "trace": _id(x.get("trace_id")),
            "to": x.get("destination"),
            "amount": str(x.get("amount")),
        }
        for x in _tvm_transfers(base, payer, jetton, start, end, api_key)
        if not x.get("transaction_aborted")
    ]


def _tvm_transfers(base: str, owner: str, jetton: str, start: int, end: int, api_key: str | None) -> list[dict]:
    """Return every transfer of the jetton the wallet sent between two times, as toncenter lists them, aborted ones
    included."""
    params = {
        "owner_address": owner,
        "jetton_master": jetton,
        "direction": "out",
        "start_utime": start,
        "end_utime": end,
        "limit": TON_SCAN_PAGE,
    }
    found: list = []
    for page in range(TON_SCAN_PAGES):  # read every page, not just the first
        got = _toncenter(base, "/jetton/transfers", {**params, "offset": page * TON_SCAN_PAGE}, api_key)
        rows = got.get("jetton_transfers") or []
        found += rows
        if len(rows) < TON_SCAN_PAGE:
            return found
    raise ChainUnreachable(f"more than {TON_SCAN_PAGE * TON_SCAN_PAGES} transfers in the span: not all listed")


class OnChainChecks:
    """`check_on_chain()` as a check for `verify()`.

    `verify(receipts, keys, checks=[OnChainChecks(rpc={...})])` fails at the first settled receipt the chain
    doesn't back. An endpoint that doesn't answer isn't held against the receipt; use `check_on_chain()` to see what
    went unchecked.

    Args:
        rpc: Each network's endpoint, as `check_on_chain()` takes it.
        toncenter_api_key: Your toncenter key, if you have one.
    """

    def __init__(self, *, rpc: dict, toncenter_api_key: str | None = None) -> None:
        self.rpc, self.toncenter_api_key = rpc, toncenter_api_key

    def check_chain(self, chain: list[dict]) -> tuple[str, str | None] | None:
        """Check one chain's settled receipts on-chain, without the wallet scan.

        Args:
            chain: The chain's receipts, as dicts, in chain order.

        Returns:
            `(reason, receipt id)` for the first mismatch, or None.
        """
        report = check_on_chain(chain, rpc=self.rpc, toncenter_api_key=self.toncenter_api_key, scan_wallets=False)
        if report.mismatched:
            rid, why = report.mismatched[0]
            return why, rid
        return None


def _evm_transfer(url: str, t: dict) -> str | None:
    """EVM: return None when the transaction succeeded and moved the amount, else what the chain says instead."""
    w3 = _evm_node(url)
    receipt = _found(lambda: _evm_read(lambda: w3.eth.get_transaction_receipt(t["tx"])))
    if receipt is None:
        return f"no transaction {t['tx']} on {t['network']}"
    if receipt.get("status") != 1:
        return f"transaction {t['tx']} failed on {t['network']}"
    token, to = t["token"].lower(), t["to"].lower()
    payer, amount = (t["payer"] or "").lower(), int(t["amount"])
    moved = []
    for log in receipt.get("logs") or []:
        topics = [evm.hex0x(x) for x in log.get("topics") or []]
        if str(log.get("address", "")).lower() != token or len(topics) != 3 or topics[0] != TRANSFER:
            continue
        frm, dst, value = "0x" + topics[1][-40:], "0x" + topics[2][-40:], evm.uint(log.get("data"))
        moved.append((frm, dst, value))
        if dst == to and value == amount and (not payer or frm == payer):
            return None
    if not moved:
        return f"transaction {t['tx']} moved none of token {t['token']}"
    return (
        f"transaction {t['tx']} didn't move {amount} (atomic) of {t['token']} "
        f"{'from ' + t['payer'] + ' ' if t['payer'] else ''}to {t['to']}"
    )


def _svm_transfer(url: str, t: dict) -> str | None:
    """Solana: return None when the transaction succeeded and balances moved by the amount, payer to payee."""
    params = [t["tx"], {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0, "commitment": "confirmed"}]
    tx = _found(lambda: _rpc(url, "getTransaction", params))
    if tx is None:
        return f"no transaction {t['tx']} on {t['network']}"
    meta = tx.get("meta") or {}
    if meta.get("err") is not None:
        return f"transaction {t['tx']} failed on {t['network']}"
    delta: dict[str, int] = {}
    for sign, key in ((-1, "preTokenBalances"), (1, "postTokenBalances")):
        for b in meta.get(key) or []:
            if b.get("mint") == t["token"]:
                owner = b.get("owner")
                delta[owner] = delta.get(owner, 0) + sign * int((b.get("uiTokenAmount") or {}).get("amount") or 0)
    if not delta:
        return f"transaction {t['tx']} moved none of token {t['token']}"
    amount = int(t["amount"])
    if delta.get(t["to"], 0) != amount or (t["payer"] and delta.get(t["payer"], 0) != -amount):
        who = f"from {t['payer']} " if t["payer"] else ""
        return f"transaction {t['tx']} didn't move {amount} (atomic) of {t['token']} {who}to {t['to']}"
    return None


def _tvm_transfer(base: str, t: dict, api_key: str | None) -> str | None:
    """TON: return None when the payer's transaction wasn't aborted and its trace sent the amount to the payee."""
    found = _found(lambda: _toncenter(base, "/transactions", {"hash": t["tx"]}, api_key).get("transactions")) or []
    if not found:
        return f"no transaction {t['tx']} on {t['network']}"
    tx = found[0]
    if t["payer"] and str(tx.get("account", "")).lower() != t["payer"].lower():
        return f"transaction {t['tx']} isn't the payer's ({t['payer']})"
    if (tx.get("description") or {}).get("aborted"):
        return f"transaction {t['tx']} was aborted on {t['network']}"
    now = int(tx.get("now") or 0)
    # the transfer follows the payer's transaction within the same trace
    transfers = _tvm_transfers(base, t["payer"] or tx["account"], t["token"], now - 60, now + 600, api_key)
    mine = [x for x in transfers if x.get("trace_id") == tx.get("trace_id")]
    t["trace"] = _id(tx.get("trace_id"))  # what makes this trace's transfers recognized, when the wallet is listed
    if not mine:
        return f"transaction {t['tx']} sent none of token {t['token']}"
    for x in mine:
        if str(x.get("destination", "")).lower() == t["to"].lower() and int(x.get("amount") or 0) == int(t["amount"]):
            if x.get("transaction_aborted"):
                return f"the transfer in transaction {t['tx']}'s trace was aborted"
            return None
    return f"transaction {t['tx']} didn't send {t['amount']} (atomic) of {t['token']} to {t['to']}"


def _id(value: object) -> str | None:
    """Return a transaction's or trace's id as a node gave it; ChainUnreachable for one that isn't text."""
    if value is None or isinstance(value, str):
        return value
    raise ChainUnreachable(f"the endpoint gave an id that isn't text ({str(value)[:80]})")


def _asked[T](ask: Callable[[], T]) -> T:
    """Ask a node. An answer that can't be read is no answer, but a package that isn't installed is the caller's to
    fix: a check that couldn't run must never look like one that passed."""
    try:
        return ask()
    except (ChainUnreachable, ImportError):
        raise
    except Exception as e:
        raise ChainUnreachable(f"the endpoint's answer can't be read ({type(e).__name__}: {str(e)[:200]})") from e


def _toncenter(base: str, path: str, params: dict, api_key: str | None) -> dict:
    if not base.startswith(("https://", "http://")):
        raise ChainUnreachable(f"not an http(s) toncenter URL: {base}")
    try:
        return toncenter_get(base, path, params, api_key)
    except (OSError, ValueError) as e:
        raise ChainUnreachable(f"toncenter didn't answer ({type(e).__name__}: {e})") from e


def _by_nonce(url: str, t: dict, receipt: dict) -> tuple[str | None, str | None]:
    """Find the transaction that used a signed x402 authorization (EIP-3009 or Permit2), by its nonce.

    Searches as x402's `resolve()` does for a lost reply. Returns `(transaction, None)`, or `(None, reason)` when
    the chain doesn't back the receipt.
    """
    try:
        from ..rails.x402 import LookupUnavailable, X402Config, X402Lookups
        from ..rails.x402._lookups import evm_outcome
    except ImportError as e:  # pragma: no cover - the x402 package is part of provo
        raise ChainUnreachable(f"can't search by nonce: {e}") from e
    detail = {
        "transferMethod": t.get("method") or "eip3009",
        "scheme": "exact",
        "network": t["network"],
        "asset": t["token"],
        "payer": t["payer"],
        "nonce": t["nonce"],
        "validBefore": t.get("validBefore"),
        "deadline": t.get("validBefore"),
        "payTo": t["to"],
        "amountAtomic": t["amount"],
    }
    as_x402 = {**receipt, "railDetail": detail}
    lookups = X402Lookups(X402Config(rpc={t["network"]: url}))
    try:
        outcome = evm_outcome(lookups, as_x402, detail)
    except LookupUnavailable as e:
        raise ChainUnreachable(str(e)) from e
    except ImportError as e:
        raise ImportError(f"searching by nonce needs the x402 SDK's evm ({e}): {pip('x402', 'evm')}") from e
    except OSError as e:
        raise ChainUnreachable(f"the RPC endpoint didn't answer ({type(e).__name__}: {e})") from e
    if outcome is None:
        return None, f"the authorization (nonce {t['nonce']}) hasn't been used on-chain"
    if outcome.status.value != "settled":
        return None, f"the authorization (nonce {t['nonce']}) expired unused: nothing moved"
    return outcome.rail_reference, None


def _evm_node(url: str) -> Web3:
    """Return a web3 client for an EVM node; ChainUnreachable for a URL that isn't http(s)."""
    try:
        return evm.node(url)
    except ValueError as e:
        raise ChainUnreachable(str(e)) from e


def _evm_read[T](call: Callable[[], T]) -> T | None:
    """Read once from an EVM node: its answer, or None while it has none. ChainUnreachable when it fails."""
    try:
        return evm.read(call)
    except evm.RpcError as e:
        raise ChainUnreachable(f"RPC error: {e}") from e
    except (OSError, ValueError) as e:
        raise ChainUnreachable(f"the RPC endpoint didn't answer ({type(e).__name__}: {e})") from e


def _rpc(url: str, method: str, params: list) -> Any:
    if not url.startswith(("https://", "http://")):
        raise ChainUnreachable(f"not an http(s) RPC URL: {url}")
    try:
        return json_rpc(url, method, params)
    except RpcError as e:
        raise ChainUnreachable(f"RPC error: {e}") from e
    except (OSError, ValueError) as e:
        raise ChainUnreachable(f"the RPC endpoint didn't answer ({type(e).__name__}: {e})") from e
