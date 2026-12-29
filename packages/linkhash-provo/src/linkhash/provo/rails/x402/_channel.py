"""Record what happened on chain to a batch-settlement channel since your receipts, read from the
x402BatchSettlement contract's events only when you call `resolve_channel()`.
"""

from __future__ import annotations

import json
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING, cast

from linkhash.core.times import now_rfc3339

from ..._internal import _evm as evm
from ..._internal.block._receipts import check_own_receipt, money
from ..._internal.vault._checks import countersigned
from ...spec.models import EXACT, Money
from ...spec.outcome import Outcome
from ...spec.receipt import Receipt, as_dict, build, carried
from ...spec.sealing import seal
from . import _batch
from ._common import log, token
from ._lookups import X402Config

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from eth_typing import HexStr
    from linkhash.core.signing import RecordSigner
    from web3 import Web3
    from web3.types import FilterParams

    from ..._internal.vault._vault import Vault

RAIL = "x402"
# a step's own evidence: not carried over to the receipts that record what the chain did later
_STEP = ("channelAction", "cumulativeAmount", "voucherSignature", "acceptedCumulative", "chargedAmount", "txHash")
_STEP += ("logIndex", "settledTotal", "resolvesReceiptId", "resolvesVia", "amountAtomic", "depositMethod")
_STEP += ("errorReason", "sellerError")


def resolve_channel(
    receipts: Iterable[Receipt | dict],
    *,
    prev_hash: str | None,
    signer: RecordSigner,
    config: X402Config | None = None,
    channel: str | None = None,
    vault: Vault | None = None,
) -> list[Receipt]:
    """Read what happened on chain to the batch-settlement channels your receipts record, as new receipts.

    Makes a receipt for each claim the receiver made from escrow (`settled`), each time the rest came back (`released`,
    by a cooperative refund or a withdrawal), and each deposit whose reply was lost, once the chain shows it
    (`escrowed`). A claim resolves the requests its running total covers; money coming back resolves those no claim
    covered. Only channels with something open are read: a pending or unknown request, an unknown deposit, or money
    still in escrow. Never pays, and reads the chain only when you call it.

    Args:
        receipts: Your receipts, all of them or at least each channel's, as dicts or `Receipt`s.
        prev_hash: The hash of your newest receipt; the first new receipt is linked after it.
        signer: The key that signed your receipts; it signs the new ones.
        config: The RPC URL per network (`X402Config.rpc`).
        channel: One channel id, to read that channel alone.
        vault: What `provo.vault()` made, when a vault authorized the channel's deposit. Each claim's receipt is then
            countersigned by the vault, under the deposit's approval. The vault's answer never makes this fail.

    Returns:
        The new receipts, oldest first, each linked after the one before. Empty when nothing new happened. Save them in
        order.

    Raises:
        ValueError: A receipt was edited or wasn't signed by `signer`.
    """
    config = config or X402Config()
    rs = [as_dict(r) for r in receipts]
    channels: dict[str, list[dict]] = {}
    for r in rs:
        d = r.get("railDetail") or {}
        mine = d.get("rail") == RAIL and d.get("scheme") == _batch.SCHEME and d.get("channelId")
        if mine and (channel is None or str(d["channelId"]).lower() == channel.lower()):
            channels.setdefault(str(d["channelId"]).lower(), []).append(r)
    made: list[Receipt] = []
    for cid, mine in channels.items():
        for r in mine:
            check_own_receipt(r, signer)
        state = _Channel(cid, mine, config)
        if not state.open():
            continue
        try:
            events = state.events()
        except (OSError, json.JSONDecodeError) as e:
            log.warning("x402: couldn't read channel %s's events: %s", cid, e)
            continue
        for event in events:
            for receipt in state.receipts_for(event, prev=made[-1].receipt_hash if made else prev_hash, signer=signer):
                made.append(receipt)
    if vault is not None:
        made = [_countersigned(vault, r, channels) for r in made]
    return made


def _countersigned(vault: Vault, receipt: Receipt, channels: dict[str, list[dict]]) -> Receipt:
    """A claim's receipt, countersigned by the vault under the approval of its channel's deposit."""
    d = receipt.to_dict()
    detail = d.get("railDetail") or {}
    if d["outcome"]["status"] != "settled" or detail.get("channelAction") != "claim":
        return receipt
    mine = channels.get(str(detail.get("channelId")).lower(), [])
    deposit = next((r for r in mine if _is_deposit(r) and (r.get("verdict") or {}).get("decisions")), None)
    return receipt if deposit is None else receipt.replaced(countersigned(vault, d, resolves=deposit))


class _Channel:
    """One channel's receipts, what they already record, and the receipts its new events call for."""

    def __init__(self, cid: str, mine: list[dict], config: X402Config) -> None:
        self.cid, self.mine, self.config = cid, mine, config
        detail = mine[0]["railDetail"]
        self.network, self.asset = str(detail.get("network")), str(detail.get("asset"))
        self.escrow = detail.get("escrow")
        resolved = {(r.get("railDetail") or {}).get("resolvesReceiptId") for r in mine} - {None}
        self.recorded = {_mark(r) for r in mine if (r.get("railDetail") or {}).get("logIndex") is not None}
        self.escrowed = {str(r.get("railReference")).lower() for r in mine if r["outcome"]["status"] == "escrowed"}
        self.requests = [r for r in mine if _is_request(r)]
        self.deposits = [r for r in mine if _is_deposit(r)]
        self.open_requests = [
            r
            for r in self.requests
            if r["outcome"]["status"] in ("pending", "settlement_unknown") and r["receiptId"] not in resolved
        ]
        self.open_deposits = [
            r
            for r in self.deposits
            if r["outcome"]["status"] == "settlement_unknown" and r["receiptId"] not in resolved
        ]
        totals = [int(r["railDetail"]["settledTotal"]) for r in mine if r["railDetail"].get("settledTotal") is not None]
        self.settled_total = max(totals, default=0)
        self.covered = {r["receiptId"] for r in self.requests if _cumulative(r) <= self.settled_total}
        moved = {"escrowed": Decimal(0), "out": Decimal(0)}
        for r in mine:
            status, amount = r["outcome"]["status"], (r.get("amountSettled") or {}).get("amount")
            if status in ("escrowed", "settled", "released") and amount is not None:
                with localcontext(EXACT):  # whatever precision the host set
                    moved["escrowed" if status == "escrowed" else "out"] += Decimal(str(amount))
        self.held = moved["escrowed"] > moved["out"]  # money still in escrow

    def open(self) -> bool:
        """Anything to ask the chain about: an open request or deposit, or money still in escrow."""
        live = [r for r in self.open_requests if r["receiptId"] not in self.covered]
        return bool(live or self.open_deposits or self.held)

    def events(self) -> list[dict]:
        """The channel's contract logs, oldest first, from its first deposit's block (or the chain's last
        log_window_blocks blocks, when no deposit names its transaction), and as many blocks before it when a deposit
        that names none is open."""
        url = self.config.rpc.get(self.network)
        if not url:
            raise OSError(f"no RPC for {self.network} (X402Config.rpc)")
        escrow = self.escrow or _batch.contract()
        w3 = evm.node(url)
        latest = _latest(w3)
        start = None
        for r in self.deposits:
            tx = evm.tx_hash(r.get("railReference") or (r.get("railDetail") or {}).get("txHash"))
            found = _read(lambda tx=tx: w3.eth.get_transaction_receipt(cast("HexStr", tx))) if tx else None
            if found and found.get("blockNumber") is not None:
                block = int(found["blockNumber"])
                start = block if start is None else min(start, block)
        window = max(int(self.config.log_window_blocks), 1)
        start = max(latest - window + 1, 0) if start is None else start
        if any(not _names_tx(r) for r in self.open_deposits):  # one whose reply was lost may be before the first named
            start = max(start - window, 0)
        topics = [[_batch.topic(n) for n in _batch.EVENTS], self.cid]
        logs: list = []
        while start <= latest:
            end = min(start + window - 1, latest)
            query = cast(  # web3 types a topic as HexStr; these are plain hex strings
                "FilterParams",
                {"address": evm.address(escrow), "topics": topics, "fromBlock": start, "toBlock": end},
            )
            logs += [x for x in _read(lambda q=query: w3.eth.get_logs(q)) or [] if not x.get("removed")]
            start = end + 1
        logs.sort(key=lambda x: (int(x["blockNumber"]), int(x["logIndex"])))
        return logs

    def receipts_for(self, log_entry: dict, *, prev: str | None, signer: RecordSigner) -> list[Receipt]:
        decoded = _batch.decode_log(log_entry)
        if decoded is None or decoded[1]["channelId"] != self.cid:
            return []
        name, args = decoded
        where = {"txHash": evm.hex0x(log_entry["transactionHash"]), "logIndex": int(log_entry["logIndex"])}
        made: list[Receipt] = []

        def add(
            kind: str,
            outcome: Outcome,
            base: dict,
            key: str,
            detail: dict,
            amount: dict,
            intent_from: dict | None = None,
        ) -> None:
            mark = (where["txHash"].lower(), where["logIndex"], kind)
            if mark in self.recorded:
                return
            made.append(
                _movement(
                    base,
                    outcome,
                    key=key,
                    detail=detail,
                    amount=amount,
                    signer=signer,
                    prev=made[-1].receipt_hash if made else prev,
                    intent_from=intent_from,
                )
            )
            self.recorded.add(mark)

        if name == "Deposited":
            if where["txHash"].lower() in self.escrowed:  # a receipt names it already
                return []
            target = next((r for r in self.open_deposits if _deposit_matches(r, args["amount"], where["txHash"])), None)
            if target is not None:  # a deposit whose reply was lost: the chain shows it moved
                self.open_deposits.remove(target)
                moved = self._money(args["amount"])
                detail = self._detail(target, where, channelAction="deposit", amountAtomic=str(args["amount"]))
                detail["resolvesReceiptId"] = target["receiptId"]
                add(
                    "escrowed",
                    Outcome.escrowed(where["txHash"], Money(**moved)),
                    target,
                    target["idempotencyKey"],
                    detail,
                    moved,
                )
        elif name == "Claimed":
            self._claim(add, where, int(args["newTotalClaimed"]), int(args["claimAmount"]))
        elif name in ("Refunded", "WithdrawFinalized"):
            uncovered = [r for r in self.open_requests if r["receiptId"] not in self.covered]
            base = uncovered[-1] if uncovered else (self.deposits or self.mine)[0]
            action = "refund" if name == "Refunded" else "withdraw"
            detail = self._detail(base, where, channelAction=action, settledTotal=str(self.settled_total))
            if uncovered:
                detail["resolvesReceiptId"] = base["receiptId"]
            key = base["idempotencyKey"] if uncovered else f"{RAIL}:{self.cid}:{where['txHash']}:{where['logIndex']}"
            if int(args["amount"]) > 0:
                back = self._money(args["amount"])
                add(
                    "released",
                    Outcome.released(where["txHash"], Money(**back)),
                    base,
                    key,
                    detail,
                    back,
                    intent_from=(self.deposits or [base])[0],
                )
            self.covered |= {r["receiptId"] for r in uncovered}
        return made

    def _claim(self, add: Callable[..., None], where: dict, total: int, delta: int) -> None:
        """A claim up to total (escrow to the receiver, delta this time): it resolves the open requests whose
        running total it covers, naming the last."""
        newly = [r for r in self.open_requests if r["receiptId"] not in self.covered and _cumulative(r) <= total]
        paid = self._money(delta)
        if newly:
            base, key = newly[-1], newly[-1]["idempotencyKey"]
            with localcontext(EXACT):
                covered = sum((Decimal(r["offer"]["amount"]["amount"]) for r in newly), Decimal(0)).normalize()
            agreed = {"amount": format(covered, "f"), "currency": base["offer"]["amount"]["currency"]}
        else:  # a claim of a voucher no receipt here records (a crash, say): it resolves nothing
            base, key, agreed = (
                (self.deposits or self.mine)[0],
                f"{RAIL}:{self.cid}:{where['txHash']}:{where['logIndex']}",
                paid,
            )
        detail = self._detail(base, where, channelAction="claim", settledTotal=str(total))
        if newly:
            detail["resolvesReceiptId"] = base["receiptId"]
        if delta > 0:
            add("settled", Outcome.settled(where["txHash"], Money(**paid)), base, key, detail, agreed)
        self.covered |= {r["receiptId"] for r in newly}
        self.settled_total = max(self.settled_total, total)

    def _money(self, atomic: int) -> dict:
        symbol, decimals = token(self.asset, self.network, {k.lower(): v for k, v in self.config.assets.items()})
        if decimals is None:
            raise ValueError(f"unknown decimals for {self.asset} (X402Config.assets)")
        return money(atomic, decimals, symbol)

    def _detail(self, base: dict, where: dict, **fields: str) -> dict:
        """The channel's railDetail (from base, without its own step's evidence), with this event's."""
        kept = {k: v for k, v in (base.get("railDetail") or {}).items() if k not in _STEP}
        return {**kept, **where, "resolvesVia": "chain_query", **fields}


def _movement(
    base: dict,
    outcome: Outcome,
    *,
    key: str,
    detail: dict,
    amount: dict,
    signer: RecordSigner,
    prev: str | None,
    intent_from: dict | None = None,
) -> Receipt:
    """A receipt for a movement the chain shows, built from base (the receipt it resolves, or the channel's first)."""
    intent = (intent_from or base)["intent"]
    body = build(
        idempotency_key=key,
        signer=signer,
        agent_name=base["agent"]["name"],
        url=None,
        to=base["intent"]["to"],
        mandate_ref=intent.get("mandateRef"),
        mandate=intent.get("mandate"),
        max_money=amount,
        offer={**base["offer"], "amount": amount},
        verdict=None,
        outcome=outcome,
        rail=RAIL,
        rail_detail=detail,
        created_at=base["timestamps"]["createdAt"],
        rail_submitted_at=base["timestamps"]["railSubmittedAt"],
        final_at=now_rfc3339(),
        **carried(base),  # the principal, purpose and attempt number of the receipt it resolves
    )
    return Receipt(seal(body, prev, signer), body.full_rail_detail)


def _read[T](call: Callable[[], T]) -> T | None:
    """One read of the chain, through web3: its result (None: the node has none yet); OSError when the node errs or
    can't be reached, so the channel's receipts stay open."""
    try:
        return evm.read(call)
    except evm.RpcError as e:
        raise OSError(f"RPC error: {e}") from e


def _latest(w3: Web3) -> int:
    """The chain's latest block, as its node names it. A node that names none can't say where the chain is: OSError,
    as for one that can't be reached."""
    head = _read(lambda: w3.eth.block_number)
    if not isinstance(head, int):
        raise OSError(f"the node named no latest block (eth_blockNumber answered {head!r})")
    return head


def _mark(r: dict) -> tuple:
    d = r["railDetail"]
    return (str(d.get("txHash") or "").lower(), int(d["logIndex"]), r["outcome"]["status"])


def _is_request(r: dict) -> bool:
    d = r.get("railDetail") or {}
    return d.get("cumulativeAmount") is not None and "resolvesVia" not in d


def _is_deposit(r: dict) -> bool:
    d = r.get("railDetail") or {}
    if r["outcome"]["status"] == "escrowed":
        return True
    return d.get("channelAction") == "deposit" and not _is_request(r) and "resolvesVia" not in d


def _cumulative(r: dict) -> int:
    return int(r["railDetail"]["cumulativeAmount"])


def _names_tx(r: dict) -> bool:
    return evm.tx_hash(r.get("railReference") or r["railDetail"].get("txHash")) is not None


def _deposit_matches(r: dict, amount: int, tx: str) -> bool:
    d = r["railDetail"]
    if d.get("txHash"):
        return str(d["txHash"]).lower() == tx.lower()
    return str(d.get("amountAtomic")) == str(amount)
