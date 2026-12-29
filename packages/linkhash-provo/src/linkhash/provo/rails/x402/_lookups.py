"""Read a payment's on-chain trace when its reply was lost, for `resolve()`: EVM (EIP-3009 and Permit2, exact and
upto), Solana and TON.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING, Any, cast

from linkhash.core.errors import LinkHashError
from linkhash.core.times import parse_rfc3339

from ..._internal import _evm as evm
from ..._internal._jsonrpc import RpcError, json_rpc, toncenter_get
from ...spec.models import EXACT, Money
from ...spec.outcome import ErrorCode, Outcome, Stage
from ...spec.receipt import as_dict
from ._common import caip2, log

if TYPE_CHECKING:
    from collections.abc import Callable

    from eth_typing import HexStr
    from web3 import Web3
    from web3.types import FilterParams
    from x402.schemas import PaymentPayload, PaymentPayloadV1

    from ...spec.receipt import Receipt


def lookup_data(payload: PaymentPayload | PaymentPayloadV1 | dict) -> dict:
    """Return what identifies a signed payment on its chain, for the receipt's `railDetail`.

    On EVM that is the payer, nonce and expiry; on Solana, the payer's own signature and the transaction's blockhash; on
    TON, the signed body's hash.

    Args:
        payload: The SDK's payment payload, or its dict.

    Returns:
        The lookup fields, with `transferMethod` naming the kind.
    """
    inner = cast("PaymentPayload", payload).payload if hasattr(payload, "payload") else cast("dict", payload)["payload"]
    if "authorization" in inner:  # EVM, EIP-3009
        a = inner["authorization"]
        return {
            "transferMethod": "eip3009",
            "payer": a["from"],
            "nonce": a["nonce"],
            "validBefore": int(a["validBefore"]),
        }
    if "permit2Authorization" in inner:  # EVM, Permit2
        p = inner["permit2Authorization"]
        return {
            "transferMethod": "permit2",
            "payer": p["from"],
            "nonce": str(p["nonce"]),
            "deadline": int(p["deadline"]),
        }
    if "settlementBoc" in inner:  # TON: the facilitator relays this signed body unchanged
        from pytoniq_core import Cell, MessageAny

        msg = MessageAny.deserialize(Cell.one_from_boc(base64.b64decode(inner["settlementBoc"])).begin_parse())
        return {
            "transferMethod": "tvm",
            "payer": msg.info.dest.to_str(is_user_friendly=False),
            "tonBodyHash": msg.body.hash.hex(),
        }
    if "transaction" in inner:  # Solana: the id is the fee payer's signature, added when settling; ours is known
        from solders.transaction import VersionedTransaction

        tx = VersionedTransaction.from_bytes(base64.b64decode(inner["transaction"]))
        keys, signed = tx.message.account_keys, [i for i, sig in enumerate(tx.signatures) if bytes(sig) != bytes(64)]
        mine = next((i for i in signed if i > 0), signed[0] if signed else None)  # slot 0: the facilitator's
        if mine is None:
            return {"transferMethod": "svm"}
        return {
            "transferMethod": "svm",
            "payer": str(keys[mine]),
            "payerSignature": str(tx.signatures[mine]),
            "recentBlockhash": str(tx.message.recent_blockhash),
        }
    return {"transferMethod": "unknown"}


# EVM lookups, through web3.py: event topics are computed from their public signatures (the same on every
# compliant token and chain); EIP-3009's ABI and Permit2's address are the x402 SDK's own. Both need the SDK's evm
# extra, which paying already did.
AUTHORIZATION_USED = "AuthorizationUsed(address,bytes32)"  # EIP-3009 event


TRANSFER = "Transfer(address,address,uint256)"  # ERC-20 event


MARGIN_SECONDS = 120  # clock skew between the payer and the chain


SOLANA_SETTLE_SECONDS = 300  # a Solana transaction lands within ~150 blocks (~1 minute) of its blockhash, or never


TON_PAGE, TON_MAX_PAGES = 100, 20  # the payer wallet's transactions, from the payment on


# Permit2's nonce bitmap, which the x402 SDK's ABIs don't carry: nonceBitmap(owner, wordPos), 256 nonces to a word
NONCE_BITMAP_ABI = {
    "type": "function",
    "name": "nonceBitmap",
    "stateMutability": "view",
    "inputs": [{"name": "owner", "type": "address"}, {"name": "wordPos", "type": "uint256"}],
    "outputs": [{"name": "", "type": "uint256"}],
}


def _authorization_state_abi() -> list:
    """EIP-3009's authorizationState(authorizer, nonce), as the x402 SDK's ABI has it."""
    from x402.mechanisms.evm.constants import AUTHORIZATION_STATE_ABI

    return AUTHORIZATION_STATE_ABI


def permit2_address() -> str:
    from x402.mechanisms.evm.constants import PERMIT2_ADDRESS

    return PERMIT2_ADDRESS


TONCENTER = {"tvm:-3": "https://testnet.toncenter.com/api/v3", "tvm:-239": "https://toncenter.com/api/v3"}


def _sent_epoch(receipt: Receipt | dict) -> float | None:
    """When the payment was handed to the rail (or, failing that, created): it
    can't have settled before then."""
    d = as_dict(receipt)
    t = d.get("timestamps") or {}
    ts = t.get("railSubmittedAt") or t.get("createdAt")
    return parse_rfc3339(ts).timestamp() if ts else None


def _no_rpc(network: str) -> str:
    """Return the message for a missing RPC: a setup mistake, raised rather than resolved as None."""
    return f"no RPC for {network}: give X402Config(rpc={{{network!r}: url}}), or its rpc_url (rails.resolve)"


class LookupUnavailable(LinkHashError):
    """Raised when the chain can't tell yet what happened to a payment."""


@dataclass(kw_only=True)
class X402Config:
    """Settings for resolving x402 payments from the chain. Paying is your x402 client's job.

    Attributes:
        rpc: An RPC URL per CAIP-2 network, for example `{"eip155:84532": url}`.
        toncenter_api_key: A toncenter API key, for TON.
        toncenter_url: Another toncenter v3 API than toncenter's own for the network, for example a stand-in's.
        log_window_blocks: How many blocks each `eth_getLogs` call reads. Public nodes cap the range (Base Sepolia's
            at 100 blocks).
        assets: Tokens outside the SDK's tables, as `{address: (symbol, decimals)}`, for reading a channel's amounts.

    Raises:
        ValueError: An RPC or toncenter URL isn't http(s).
    """

    rpc: dict = field(default_factory=dict)
    toncenter_api_key: str | None = None
    toncenter_url: str | None = None  # None: toncenter's own for the network (TONCENTER)
    log_window_blocks: int = 100
    assets: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        bad = [
            u
            for u in [*self.rpc.values(), self.toncenter_url]
            if u is not None and not str(u).startswith(("https://", "http://"))
        ]
        if bad:
            raise ValueError(f"RPC URLs must be http(s): {bad}")


class X402Lookups:
    """Read x402 payments' on-chain traces on EVM, Solana and TON, as `resolve()` does.

    Args:
        config: The RPC URLs and other lookup settings. None for defaults.
    """

    def __init__(self, config: X402Config | None = None) -> None:
        self.config = config or X402Config()

    def get_outcome(self, receipt: Receipt | dict) -> Outcome | None:
        """Return what happened to a payment whose reply was lost, read from the chain.

        Uses what the receipt recorded in `railDetail`.

        Args:
            receipt: The open receipt.

        Returns:
            The outcome, or None while the chain can't tell.

        Raises:
            ValueError: The config has no RPC (or toncenter API) for the payment's network.
        """
        d = as_dict(receipt)
        x = dict(d.get("railDetail") or {})
        if x.get("network") not in self.config.rpc:  # a v1 receipt names "base-sepolia"; the RPCs are by CAIP-2
            x["network"] = caip2(x.get("network"))
        method = x.get("transferMethod")
        try:
            if x.get("scheme") not in (None, "exact", "upto"):
                raise LookupUnavailable(f"{x.get('scheme')}: the settled amount can't be read from the chain yet")
            if x.get("scheme") == "upto" and method != "permit2":
                raise LookupUnavailable(f"upto over {method}: the x402 SDK settles upto with Permit2 only")
            if method in ("eip3009", "permit2"):
                return evm_outcome(self, receipt, x)
            if method == "tvm":
                return self._ton_outcome(receipt, x)
            if method == "svm":
                return self._svm_outcome(receipt, x)
            raise LookupUnavailable("the receipt records no on-chain lookup for this payment")
        except LookupUnavailable as e:
            log.warning(
                "x402: can't resolve %s yet: %s",
                (receipt.get("receiptId") if isinstance(receipt, dict) else getattr(receipt, "receipt_id", "?")),
                e,
            )
            return None

    # ---- lookups ---------------------------------------------------------------

    def _amount(self, receipt: Receipt | dict) -> Money:
        d = as_dict(receipt)
        a = d["offer"]["amount"]
        if a is None:
            raise ValueError("this receipt doesn't say what was asked for, so what moved can't be read against it")
        return Money(a["amount"], a["currency"])

    def _scaled(self, receipt: Receipt | dict, x: dict, atomic: int) -> Money:
        """An atomic amount of the offer's token, in the offer's units (the offer's amount over its atomic amount)."""
        offered = self._amount(receipt)
        with localcontext(EXACT):  # whatever precision the host set
            unit = Decimal(offered.amount) / Decimal(int(x["amountAtomic"]))
            return Money(format((unit * atomic).normalize(), "f"), offered.currency)

    def _upto_transfer(self, w3: Web3, x: dict, tx: str) -> tuple[str, int] | None:
        """The transaction the facilitator reported: the token it moved from the payer to payTo."""
        rcpt = evm_read(f"eth_getTransactionReceipt {tx}", lambda: w3.eth.get_transaction_receipt(cast("HexStr", tx)))
        if rcpt.get("status") != 1:
            return None
        want = [evm.topic(TRANSFER), evm.word(x["payer"]), evm.word(x["payTo"])]
        for lg in rcpt.get("logs") or []:
            if (
                str(lg.get("address", "")).lower() == x["asset"].lower()
                and [evm.hex0x(t) for t in lg["topics"]] == want
            ):
                return tx, evm.uint(lg.get("data"))
        return None

    def _find_log(self, w3: Web3, filt: dict, x: dict, sent: float | None, expires: int) -> tuple[str, int] | None:
        """Return `(transaction, atomic amount moved)`, or None.

        Searches forward window by window, from the block when the payment was sent to the block when its authorization
        expired, since it can't settle outside that span; or to the latest block if it hasn't expired yet.
        """
        latest = int(evm_read("eth_blockNumber", lambda: w3.eth.block_number))
        start = block_at(w3, sent - MARGIN_SECONDS, latest) if sent is not None else 0
        end = latest
        if expires and expires + MARGIN_SECONDS < block_timestamp(w3, latest):
            end = min(latest, block_at(w3, expires + MARGIN_SECONDS, latest))
        window = max(self.config.log_window_blocks, 1)
        unread: LookupUnavailable | None = None  # a transfer whose transaction the node didn't give: it may be ours
        for frm in range(start, end + 1, window):
            to = min(frm + window - 1, end)
            logs = evm_read(
                "eth_getLogs",
                lambda frm=frm, to=to: w3.eth.get_logs(cast("FilterParams", {**filt, "fromBlock": frm, "toBlock": to})),
            )
            if x["transferMethod"] != "permit2":
                if logs:
                    return evm.hex0x(logs[0]["transactionHash"]), evm.uint(
                        logs[0].get("data")
                    )  # EIP-3009's has no data
                continue
            # Permit2 has no per-nonce event: each transfer of the amount, confirmed by the nonce in its call
            want, nonce = int(x["amountAtomic"]), format(int(x["nonce"]), "064x")
            upto = x.get("scheme") == "upto"  # any amount up to what was signed
            for lg in logs:
                moved = evm.uint(lg.get("data"))
                if not (moved <= want if upto else moved == want):
                    continue
                tx = evm.hex0x(lg["transactionHash"])
                try:
                    call = evm_read(
                        f"eth_getTransactionByHash {tx}", lambda tx=tx: w3.eth.get_transaction(cast("HexStr", tx))
                    )
                except LookupUnavailable as e:  # one node behind a public RPC's load balancer: the others may say
                    unread = unread or e
                    continue
                if nonce in evm.hex0x(call["input"]):
                    return tx, moved
        if unread is not None:  # no transfer read carries the nonce, but one couldn't be read: ask again later
            raise unread
        return None

    def _svm_outcome(self, receipt: Receipt | dict, x: dict) -> Outcome | None:
        """Find a Solana payment among the payer's transactions since it was sent.

        The transaction's id is the facilitator's signature, but the payer's own signature, recorded in the receipt, is
        in it too. If it isn't there and its blockhash has expired, it can never land, so nothing moved.
        """
        network = cast("str", x.get("network"))  # a Solana receipt names its network
        if network not in self.config.rpc:
            raise ValueError(_no_rpc(network))
        if not x.get("payerSignature"):
            raise LookupUnavailable("the receipt doesn't record the payer's signature (paid before Provo recorded it)")
        expired = not (
            self._rpc(network, "isBlockhashValid", [x["recentBlockhash"], {"commitment": "confirmed"}]) or {}
        ).get("value")  # asked first: once expired, what the search finds is all there will ever be
        sent = _sent_epoch(receipt) or 0
        start, end = sent - MARGIN_SECONDS, sent + SOLANA_SETTLE_SECONDS
        opts = {"encoding": "json", "maxSupportedTransactionVersion": 0, "commitment": "confirmed"}
        before = None
        while True:
            page_opts = {"limit": 1000, "commitment": "confirmed", **({"before": before} if before else {})}
            page = self._rpc(network, "getSignaturesForAddress", [x["payer"], page_opts])
            for s in page:
                at = s.get("blockTime") or 0
                if at and at < start:
                    page = []
                    break
                if at > end:
                    continue
                tx = self._rpc(network, "getTransaction", [s["signature"], opts])
                if x["payerSignature"] not in ((tx.get("transaction") or {}).get("signatures") or []):
                    continue
                if (tx.get("meta") or {}).get("err") is not None:  # landed and failed: the transfer didn't happen
                    return Outcome.failed(
                        ErrorCode.COUNTERPARTY_REJECTED, Stage.SETTLE, message="the transaction failed on chain"
                    )
                return Outcome.settled(s["signature"], self._amount(receipt))
            if len(page) < 1000:
                break
            before = page[-1]["signature"]
        if expired:
            return Outcome.failed(
                ErrorCode.CREDENTIAL_EXPIRED,
                Stage.AUTHORIZE,
                message="the transaction's blockhash expired unsent; nothing moved",
            )
        return None

    def _ton_outcome(self, receipt: Receipt | dict, x: dict) -> Outcome | None:
        """Find a TON payment: the payer wallet's transaction whose incoming body has the recorded hash.

        The facilitator relays the payer's signed body unchanged, inside a message of its own.
        """
        self._ton_network = x.get("network")
        want = base64.b64encode(bytes.fromhex(x["tonBodyHash"])).decode()
        sent = _sent_epoch(receipt)
        params = {"account": x["payer"], "limit": TON_PAGE, "sort": "asc"}
        if sent is not None:  # from the payment on, oldest first
            params["start_utime"] = int(sent - MARGIN_SECONDS)
        for page in range(TON_MAX_PAGES):
            found = self._toncenter("/transactions", {**params, "offset": page * TON_PAGE}).get("transactions", [])
            for t in found:
                body = ((t.get("in_msg") or {}).get("message_content") or {}).get("hash")
                d = t.get("description") or {}
                if body == want and not d.get("aborted") and (d.get("compute_ph") or {}).get("success"):
                    return Outcome.settled(base64.b64decode(t["hash"]).hex(), self._amount(receipt))
            if len(found) < TON_PAGE:
                return None
        raise LookupUnavailable(
            f"TON: not in the payer's first {TON_PAGE * TON_MAX_PAGES} transactions since the payment"
        )

    def _rpc(self, network: str, method: str, params: list) -> Any:
        try:
            result = json_rpc(self.config.rpc[network], method, params)
        except RpcError as e:
            raise LookupUnavailable(f"RPC error: {e}") from e
        if result is None:  # a node not yet caught up returns null for new blocks or txs
            raise LookupUnavailable(f"the node has no answer yet for {method} {params}")
        return result

    def _toncenter(self, path: str, params: dict) -> dict:
        network = self._ton_network or "tvm:-3"
        base = self.config.toncenter_url or TONCENTER.get(network)
        if base is None:
            raise ValueError(f"no toncenter API for {network}: Provo reads {' and '.join(TONCENTER)}")
        return toncenter_get(base, path, params, self.config.toncenter_api_key)

    _ton_network: str | None = None


def evm_outcome(lookups: X402Lookups, receipt: Receipt | dict, x: dict) -> Outcome | None:
    network = x["network"]
    if network not in lookups.config.rpc:
        raise ValueError(_no_rpc(network))
    w3 = evm.node(lookups.config.rpc[network])
    head = evm_read("eth_blockNumber", lambda: w3.eth.block_number)  # one view of the chain: its state and time
    payer = evm.address(x["payer"])
    if x["transferMethod"] == "eip3009":  # the token says whether the nonce was used (EIP-3009, its x402 ABI)
        token = w3.eth.contract(address=evm.address(x["asset"]), abi=_authorization_state_abi())
        state = token.functions.authorizationState(payer, bytes.fromhex(str(x["nonce"]).removeprefix("0x")))
        used = bool(evm_read("eth_call authorizationState", lambda: state.call(block_identifier=head)))
        expires = int(x.get("validBefore") or 0)
        filt = {
            "address": evm.address(x["asset"]),
            "topics": [evm.topic(AUTHORIZATION_USED), evm.word(x["payer"]), evm.word(x["nonce"])],
        }
    else:  # Permit2's nonce bitmap: one bit per nonce, 256 to a word
        nonce = int(x["nonce"])
        permit2 = w3.eth.contract(address=evm.address(permit2_address()), abi=[NONCE_BITMAP_ABI])
        bitmap = permit2.functions.nonceBitmap(payer, nonce >> 8)
        used = (
            int(evm_read("eth_call nonceBitmap", lambda: bitmap.call(block_identifier=head))) >> (nonce & 0xFF)
        ) & 1 == 1
        expires = int(x.get("deadline") or 0)
        filt = {
            "address": evm.address(x["asset"]),
            "topics": [evm.topic(TRANSFER), evm.word(x["payer"]), evm.word(x["payTo"])],
        }
    if not used:
        # unused at a block well past its expiry, by the chain's own clock: no later block can use it
        if expires and block_timestamp(w3, head) > expires + MARGIN_SECONDS:
            return Outcome.failed(
                ErrorCode.CREDENTIAL_EXPIRED, Stage.AUTHORIZE, message="authorization expired unused; nothing moved"
            )
        return None
    d = as_dict(receipt)
    if x.get("scheme") == "upto" and d.get("railReference"):  # settled, its amount not reported: read it
        found = lookups._upto_transfer(w3, x, d["railReference"])
    else:
        found = lookups._find_log(w3, filt, x, _sent_epoch(receipt), expires)
    if found is None:
        raise LookupUnavailable(
            "the authorization is used, but its transaction wasn't found between the payment and its expiry"
        )
    tx, atomic = found
    if x.get("scheme") == "upto":  # the payer signed a most; what moved is in the Transfer event
        return Outcome.settled(tx, lookups._scaled(receipt, x, atomic))
    return Outcome.settled(tx, lookups._amount(receipt))


def block_timestamp(w3: Web3, block: int) -> int:
    return int(evm_read(f"eth_getBlockByNumber {block}", lambda: w3.eth.get_block(block))["timestamp"])


def block_at(w3: Web3, ts: float, latest: int) -> int:
    """Return the first block at or after `ts`.

    Guesses from the recent block time, then binary-searches a small range around the guess, so it never asks for old
    blocks a pruned node no longer has.
    """
    newest = block_timestamp(w3, latest)
    if ts >= newest:
        return latest
    sample = min(1_000, latest)
    per_block = max((newest - block_timestamp(w3, latest - sample)) / sample, 0.01) if sample else 1
    guess = max(int(latest - (newest - ts) / per_block), 0)
    lo, step = guess, 64
    while lo > 0 and block_timestamp(w3, lo) >= ts:  # widen down until below ts
        lo, step = max(lo - step, 0), step * 2
    hi, step = min(guess + 64, latest), 128
    while hi < latest and block_timestamp(w3, hi) < ts:  # and up until at or after it
        hi, step = min(hi + step, latest), step * 2
    while lo < hi:
        mid = (lo + hi) // 2
        if block_timestamp(w3, mid) < ts:
            lo = mid + 1
        else:
            hi = mid
    return lo


def evm_read(what: str, call: Callable[[], Any]) -> Any:
    """One read of an EVM node, through web3: LookupUnavailable when it errs, or has no answer yet."""
    try:
        result = evm.read(call)
    except evm.RpcError as e:
        raise LookupUnavailable(f"RPC error: {e}") from e
    if result is None:  # a node not yet caught up has no answer for new blocks or txs
        raise LookupUnavailable(f"the node has no answer yet for {what}")
    return result
