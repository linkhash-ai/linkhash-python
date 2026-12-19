"""The steps each option goes through, quoted or paid: its rail, its session, its payment block, and how it ended."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._marks import _MARK

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from ..block._payment import Payment
    from ._one import OnePayment


def _pick(via: dict, offered: list[str]) -> str | None:
    return next((rail for rail in via if rail in offered), None)


def _done(p: Payment) -> Payment:
    """Return the payment, or raise PolicyBlocked if something refused it before signing.

    Whoever refused, whether your policy, the user's mandate or the rail's own cap (the x402 SDK's spend controls,
    pympp's max_amount), it raises as a policy refusal does, with the block as `e.payment`."""
    from ..block._errors import PolicyBlocked

    if p.receipt is not None and p.receipt.status == "policy_blocked":
        error = p.receipt.error or {}
        raise PolicyBlocked(error.get("message") or "refused before anything was signed", payment=p) from p.error
    return p


def _block(one: OnePayment, agent_name: str) -> AbstractContextManager[Payment]:
    """The payment() block one option is paid in, for the agent named agent_name."""
    from ..block._payment import payment

    return payment(
        agent_name=agent_name,
        idempotency_key=one.idempotency_key,
        prev_hash=one.prev_hash,
        mandate_ref=one.mandate_ref,
        payee=one.payee,
        instrument=one.instrument,
    )


def _rail_of(client: object) -> str | None:
    return (getattr(client, _MARK, None) or (None,))[0]


def _session(client: object) -> bool:
    """Whether the client is an MPP session's manager, which pays each request by voucher."""
    mark = getattr(client, _MARK, None)
    return bool(mark) and mark[0] == "mpp" and mark[2] == "session"
