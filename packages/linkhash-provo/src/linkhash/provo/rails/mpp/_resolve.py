"""`resolve()` and `resolve_session()`: settle open MPP receipts by reading the chain. Never pays again."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

from linkhash.core.times import now_rfc3339

from ..._internal import _evm as evm
from ..._internal.block._receipts import check_own_receipt, money, resolving_receipt
from ..._internal.vault._checks import countersigned
from ...spec.models import EXACT, Money
from ...spec.outcome import ErrorCode, Outcome, Stage
from ...spec.receipt import Receipt, as_dict, build, carried
from ...spec.sealing import seal
from . import _escrow
from ._common import RAIL, Tokens, log

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from eth_typing import HexStr
    from linkhash.core.signing import RecordSigner
    from web3 import Web3
    from web3.types import FilterParams

    from ..._internal.vault._vault import Vault


@dataclass(kw_only=True)
class MPPConfig:
    """Where `resolve()` and `resolve_session()` read the chain.

    Tempo's public RPCs are the defaults (mainnet 4217, Moderato testnet 42431); other EVM chains need yours.

    Attributes:
        rpc: An RPC URL per chain id, merged over the defaults. Each must be http or https.
        log_range: The most blocks one `eth_getLogs` call asks for, since RPCs cap it.
        assets: Tokens outside the built-in table, as `{address: (symbol, decimals)}`.

    Raises:
        ValueError: An RPC URL is not http or https.
    """

    rpc: dict = field(default_factory=dict)
    log_range: int = 50_000
    assets: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        defaults = {4217: "https://rpc.tempo.xyz", 42431: "https://rpc.moderato.tempo.xyz"}
        self.rpc = {**defaults, **{int(k): v for k, v in self.rpc.items()}}
        bad = [u for u in self.rpc.values() if not str(u).startswith(("https://", "http://"))]
        if bad:
            raise ValueError(f"RPC URLs must be http(s): {bad}")


def resolve(
    receipt: Receipt | dict, *, prev_hash: str | None, signer: RecordSigner, config: MPPConfig | None = None
) -> Receipt | None:
    """Ask the chain what happened to a `settlement_unknown` MPP payment. Never pays again.

    It can tell for a Tempo transaction whose hash the receipt recorded, and for an EIP-3009 authorization (through
    the x402 rail's EVM lookups, which need the x402 SDK). A payment through pympp's Stripe method can't be looked
    up by the payer.

    Args:
        receipt: The open receipt, as a `Receipt` or a dict. It must be unedited and signed by `signer`.
        prev_hash: The hash of your newest receipt, which the new receipt links after.
        signer: The agent's receipt key.
        config: Where to read the chain. Defaults to `MPPConfig()`.

    Returns:
        A new receipt that resolves the open one (its `railDetail.resolvesReceiptId` names it), or None when the
        receipt isn't `settlement_unknown`, the chain can't tell yet, or the node can't be reached.

    Raises:
        ValueError: The receipt was edited or not signed by `signer`, records no amount,
            or no RPC is configured for its chain.
    """
    d = as_dict(receipt)
    check_own_receipt(d, signer)
    if d["outcome"]["status"] != "settlement_unknown":
        return None
    config = config or MPPConfig()
    x = d.get("railDetail") or {}
    try:
        outcome = _lookup_outcome(d, x, config)
    except (OSError, json.JSONDecodeError) as e:
        log.warning("mpp: couldn't reach the rail to resolve %s: %s", d.get("receiptId"), e)
        return None
    if outcome is None or not outcome.is_terminal:
        return None
    return resolving_receipt(d, outcome, rail=RAIL, via="chain_query", prev_hash=prev_hash, signer=signer)


def _rpc_of(chain: int, config: MPPConfig) -> str:
    """The node to ask about a chain. None given is a setup mistake, not "can't tell yet"."""
    if chain not in config.rpc:
        raise ValueError(f"no RPC for chain {chain}: give MPPConfig(rpc={{{chain}: url}}), or the config's rpc_url")
    return config.rpc[chain]


def _lookup_outcome(d: dict, x: dict, config: MPPConfig) -> Outcome | None:
    asked = d["offer"]["amount"]
    if asked is None:
        raise ValueError("this receipt doesn't say what was asked for, so what moved can't be read against it")
    amount = Money(**asked)
    if x.get("txHash") and x.get("chainId") is not None:
        w3 = evm.node(_rpc_of(int(x["chainId"]), config))
        r = _read(lambda: w3.eth.get_transaction_receipt(x["txHash"]))
        if r is None:
            return None  # not mined yet (or never broadcast): ask again later
        if r.get("status") == 1:
            return Outcome.settled(x["txHash"], amount)
        return Outcome.failed(
            ErrorCode.COUNTERPARTY_REJECTED, Stage.SETTLE, message="the transaction reverted; nothing moved"
        )
    if x.get("transferMethod") == "eip3009" and x.get("network"):
        from ..x402 import X402Config, X402Lookups

        chain = int(str(x["network"]).split(":")[1])
        lookups = X402Lookups(X402Config(rpc={x["network"]: _rpc_of(chain, config)}))
        return lookups.get_outcome({**d, "railDetail": {**x, "scheme": "exact"}})
    log.warning("mpp: %s records nothing the payer can look up", d.get("receiptId"))
    return None


def _read[T](call: Callable[[], T]) -> T | None:
    """Read the chain once through web3; None when the node has no answer yet.

    Raises OSError when the node errs or can't be reached, so the receipt stays open."""
    try:
        return evm.read(call)
    except evm.RpcError as e:
        raise OSError(f"RPC error: {e}") from e


def _latest(w3: Web3) -> int:
    """Return the chain's latest block number. Raises OSError when the node names none."""
    head = _read(lambda: w3.eth.block_number)
    if not isinstance(head, int):
        raise OSError(f"the node named no latest block (eth_blockNumber answered {head!r})")
    return head


# ---- MPP sessions -------------------------------------------------------------------------

_STEP = ("sessionAction", "cumulativeAmount", "voucherSignature", "acceptedCumulative", "spent", "validBefore")
_STEP += ("txHash", "logIndex", "settledTotal", "resolvesReceiptId", "resolvesVia", "amountAtomic", "problemType")


def resolve_session(
    receipts: Iterable[Receipt | dict],
    *,
    prev_hash: str | None,
    signer: RecordSigner,
    config: MPPConfig | None = None,
    channel: str | None = None,
    vault: Vault | None = None,
) -> list[Receipt]:
    """Record what happened on-chain to the MPP sessions these receipts record. Never pays.

    Reads the escrow's events (`eth_getLogs`) for each channel with something open: a pending or unknown request,
    or a deposit not yet released. Returns a receipt for each settlement (settled: from escrow to the seller), each
    release (released: the rest back to the agent), and each deposit whose reply was lost (escrowed, once the chain
    shows it). A settlement resolves the requests its running total covers, naming the last of them in
    `railDetail.resolvesReceiptId`; a release resolves those no settlement covered. It reads the chain only when you
    call it.

    Args:
        receipts: Your receipts, as dicts or `Receipt`s: all of them, or at least each session's.
        prev_hash: The hash of your newest receipt, which the first new receipt links after.
        signer: The agent's receipt key. Every session receipt must be signed by it.
        config: Where to read the chain. Defaults to `MPPConfig()`.
        channel: One channel id, to ask about that channel alone.
        vault: What `provo.vault()` made, when a vault authorized the session's deposit. Each settlement's receipt
            is then countersigned by the vault. The vault's answer never makes this fail.

    Returns:
        The new receipts, oldest first, each linked after the one before. Save them in order. Empty when nothing
        new happened.

    Raises:
        ValueError: A receipt was edited or not signed by `signer`, or a token's decimals are unknown.
    """
    config = config or MPPConfig()
    rs = [as_dict(r) for r in receipts]
    channels: dict[str, list[dict]] = {}
    for r in rs:
        d = r.get("railDetail") or {}
        mine = d.get("rail") == RAIL and d.get("intent") == "session" and d.get("channelId")
        if mine and (channel is None or d["channelId"].lower() == channel.lower()):
            channels.setdefault(d["channelId"].lower(), []).append(r)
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
            log.warning("mpp: couldn't read channel %s's events: %s", cid, e)
            continue
        for event in events:
            for receipt in state.receipts_for(event, prev=made[-1].receipt_hash if made else prev_hash, signer=signer):
                made.append(receipt)
    if vault is not None:
        made = [_countersigned(vault, r, channels) for r in made]
    return made


def _countersigned(vault: Vault, receipt: Receipt, channels: dict[str, list[dict]]) -> Receipt:
    """A settlement's receipt, countersigned by the vault under the approval of its session's deposit."""
    d = receipt.to_dict()
    detail = d.get("railDetail") or {}
    if d["outcome"]["status"] != "settled":
        return receipt
    mine = channels.get(str(detail.get("channelId")).lower(), [])
    deposit = next((r for r in mine if _is_deposit(r) and (r.get("verdict") or {}).get("decisions")), None)
    return receipt if deposit is None else receipt.replaced(countersigned(vault, d, resolves=deposit))


class _Channel(Tokens):
    """One channel's receipts, what they already record, and the receipts its new events call for."""

    def __init__(self, cid: str, mine: list[dict], config: MPPConfig) -> None:
        self.cid, self.mine, self.config = cid, mine, config
        self.assets = {k.lower(): v for k, v in (config.assets or {}).items()}
        detail = mine[0]["railDetail"]
        self.chain, self.escrow = detail.get("chainId"), detail.get("escrow") or _escrow.PRECOMPILE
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
        self.closed = any(r["outcome"]["status"] == "released" for r in mine)
        self.covered = {r["receiptId"] for r in self.requests if _cumulative(r) <= self.settled_total}

    def open(self) -> bool:
        """Anything to ask the chain about: an open request or deposit, or a channel not yet closed."""
        live = [r for r in self.open_requests if r["receiptId"] not in self.covered]
        return bool(live or self.open_deposits or (self.deposits and not self.closed))

    def events(self) -> list[dict]:
        """The channel's escrow logs, oldest first, from its first deposit's block (or the chain's last
        log_range blocks, when no deposit names its transaction)."""
        if self.chain is None or int(self.chain) not in self.config.rpc:
            raise OSError(f"no RPC for chain {self.chain} (MPPConfig.rpc)")
        w3 = evm.node(self.config.rpc[int(self.chain)])
        latest = _latest(w3)
        start = None
        for r in self.deposits:
            tx = evm.tx_hash(r.get("railReference") or (r.get("railDetail") or {}).get("txHash"))
            found = _read(lambda tx=tx: w3.eth.get_transaction_receipt(cast("HexStr", tx))) if tx else None
            if found and found.get("blockNumber") is not None:
                block = int(found["blockNumber"])
                start = block if start is None else min(start, block)
        start = max(latest - self.config.log_range + 1, 0) if start is None else start
        topics = [[_escrow.topic(n) for n in _escrow.EVENTS], self.cid]
        logs: list = []
        while start <= latest:
            end = min(start + self.config.log_range - 1, latest)
            query = cast(  # web3 types a topic as HexStr; these are plain hex strings
                "FilterParams",
                {"address": evm.address(self.escrow), "topics": topics, "fromBlock": start, "toBlock": end},
            )
            logs += [x for x in _read(lambda q=query: w3.eth.get_logs(q)) or [] if not x.get("removed")]
            start = end + 1
        logs.sort(key=lambda x: (int(x["blockNumber"]), int(x["logIndex"])))
        return logs

    def receipts_for(self, log_entry: dict, *, prev: str | None, signer: RecordSigner) -> list[Receipt]:
        decoded = _escrow.decode_log(log_entry)
        if decoded is None or decoded[1].get("channelId", "").lower() != self.cid:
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
            if (where["txHash"].lower(), where["logIndex"], kind) in self.recorded:
                return
            r = _movement(
                base,
                outcome,
                key=key,
                detail=detail,
                amount=amount,
                signer=signer,
                prev=made[-1].receipt_hash if made else prev,
                intent_from=intent_from,
            )
            self.recorded.add((where["txHash"].lower(), where["logIndex"], kind))
            made.append(r)

        if name in ("ChannelOpened", "TopUp"):
            if where["txHash"].lower() in self.escrowed:  # a receipt names it already
                return []
            amount = args["deposit"] if name == "ChannelOpened" else args["additionalDeposit"]
            action = "open" if name == "ChannelOpened" else "topUp"
            target = next((r for r in self.open_deposits if _deposit_matches(r, action, amount, where["txHash"])), None)
            if target is not None:  # a deposit whose reply was lost: the chain shows it moved
                self.open_deposits.remove(target)
                money_moved = self._money(amount)
                detail = self._detail(target, where, sessionAction=action, amountAtomic=str(amount))
                detail["resolvesReceiptId"] = target["receiptId"]
                outcome = Outcome.escrowed(where["txHash"], Money(**money_moved))
                add("escrowed", outcome, target, target["idempotencyKey"], detail, money_moved)
        elif name == "Settled":
            self._settle(
                add, where, "settle", int(args["newSettled"]), int(args["deltaPaid"]), args["cumulativeAmount"]
            )
        elif name == "ChannelClosed":
            total = int(args["settledToPayee"])
            if total > self.settled_total:
                self._settle(add, where, "close", total, total - self.settled_total, total)
            refunded = int(args["refundedToPayer"])
            uncovered = [r for r in self.open_requests if r["receiptId"] not in self.covered]
            base = uncovered[-1] if uncovered else (self.deposits or self.mine)[0]
            detail = self._detail(base, where, sessionAction="close", settledTotal=str(total))
            if uncovered:
                detail["resolvesReceiptId"] = base["receiptId"]
            key = base["idempotencyKey"] if uncovered else f"{RAIL}:{self.cid}:{where['txHash']}:{where['logIndex']}"
            if refunded > 0:
                back = self._money(refunded)
                outcome = Outcome.released(where["txHash"], Money(**back))
                add("released", outcome, base, key, detail, back, intent_from=(self.deposits or [base])[0])
            self.covered |= {r["receiptId"] for r in uncovered}
            self.closed = True
        return made

    def _settle(
        self, add: Callable[..., None], where: dict, action: str, total: int, delta: int, cumulative: int
    ) -> None:
        """A settlement up to total (escrow to the seller, delta this time): it resolves the open requests whose
        running total it covers, naming the last."""
        newly = [r for r in self.open_requests if r["receiptId"] not in self.covered and _cumulative(r) <= total]
        paid = self._money(delta)
        if newly:
            base, key = newly[-1], newly[-1]["idempotencyKey"]
            with localcontext(EXACT):  # whatever precision the host set
                covered = sum((Decimal(r["offer"]["amount"]["amount"]) for r in newly), Decimal(0)).normalize()
            agreed = {"amount": format(covered, "f"), "currency": base["offer"]["amount"]["currency"]}
        else:  # a settlement of a voucher no receipt here records (a crash, say): it resolves nothing
            base, key, agreed = (
                (self.deposits or self.mine)[0],
                f"{RAIL}:{self.cid}:{where['txHash']}:{where['logIndex']}",
                paid,
            )
        detail = self._detail(
            base, where, sessionAction=action, settledTotal=str(total), cumulativeAmount=str(cumulative)
        )
        if newly:
            detail["resolvesReceiptId"] = base["receiptId"]
        if delta > 0:
            add("settled", Outcome.settled(where["txHash"], Money(**paid)), base, key, detail, agreed)
        self.covered |= {r["receiptId"] for r in newly}
        self.settled_total = max(self.settled_total, total)

    def _money(self, atomic: int) -> dict:
        detail = self.mine[0]["railDetail"]
        challenge = SimpleNamespace(method="tempo", request={"currency": detail.get("currency")})
        symbol, decimals = self._known(challenge)
        if decimals is None:
            raise ValueError(f"unknown decimals for {detail.get('currency')} (MPPConfig.assets)")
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


def _mark(r: dict) -> tuple:
    d = r["railDetail"]
    return (str(d.get("txHash") or "").lower(), int(d["logIndex"]), r["outcome"]["status"])


def _is_request(r: dict) -> bool:
    return (r.get("railDetail") or {}).get("cumulativeAmount") is not None and "resolvesVia" not in r["railDetail"]


def _is_deposit(r: dict) -> bool:
    d = r.get("railDetail") or {}
    if r["outcome"]["status"] == "escrowed":
        return True
    return d.get("sessionAction") in ("open", "topUp") and not _is_request(r) and "resolvesVia" not in d


def _cumulative(r: dict) -> int:
    return int(r["railDetail"]["cumulativeAmount"])


def _deposit_matches(r: dict, action: str, amount: int, tx: str) -> bool:
    d = r["railDetail"]
    if d.get("txHash"):
        return str(d["txHash"]).lower() == tx.lower()
    return d.get("sessionAction") == action and str(d.get("amountAtomic")) == str(amount)
