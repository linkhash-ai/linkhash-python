"""The approvals of channels' deposits, by channel: a voucher is sent to the vault under its deposit's approval,
not one of its own. Known in this process once its deposit went through the vault here; in another, from the
deposit's receipt (remember())."""

from __future__ import annotations

from linkhash.core.decision_tokens import read as read_token

_KNOWN: dict[str, tuple[str, dict, dict, dict]] = {}  # channel id -> (token, claims, intent, offer) of its deposit


def keep(channel_id: str, token: str, claims: dict, intent: dict, offer: dict) -> None:
    _KNOWN[channel_id.lower()] = (token, claims, intent, offer)


def approval_of(channel_id: str) -> tuple[str, dict, dict, dict] | None:
    return _KNOWN.get(str(channel_id).lower())


def remember(receipt: dict) -> bool:
    """A channel's deposit, from its receipt (its channel, intent, offer and the engine's allow): its vouchers can then
    be signed and checked in this process. x402's batch settlement's, or an MPP session's. Whether it was one."""
    detail = receipt.get("railDetail") or {}
    decisions = (receipt.get("verdict") or {}).get("decisions") or ()
    token = next(
        (
            d.get("decisionToken")
            for d in reversed(decisions)
            if d.get("kind") == "allow" and d.get("policyMode") == "enforce" and d.get("decisionToken")
        ),
        None,
    )
    x402_deposit = detail.get("channelAction") == "deposit"
    session_deposit = (
        detail.get("sessionAction") in ("open", "topUp") and (receipt.get("outcome") or {}).get("status") == "escrowed"
    )  # an MPP session's: the receipt that escrowed it
    if not (x402_deposit or session_deposit) or not detail.get("channelId") or token is None:
        return False
    try:
        claims = read_token(token)[1]
    except ValueError:
        return False
    keep(str(detail["channelId"]), token, claims, receipt["intent"], receipt["offer"])
    return True
