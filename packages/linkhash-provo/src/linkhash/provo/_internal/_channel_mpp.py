"""MPP sessions (Tempo payment channels) named by id.

Each payment uses a pympp session manager whose channel store is the channel's record: empty for `"new"`, else the
channel's entry with its running total and deposit. An existing channel is never topped up: `max_deposit` is its
deposit, and a payment it can't cover, or whose challenge names another channel, is refused before anything is
signed. Any process can close a channel, as pympp's own close does.
"""

from __future__ import annotations

from decimal import Decimal, localcontext
from typing import TYPE_CHECKING

from ..spec.models import EXACT
from ._channels import Channel, too_little

if TYPE_CHECKING:
    from mpp import Challenge
    from mpp.methods.tempo.session.client._session import SessionMethod
    from mpp.methods.tempo.session.client._store import ChannelEntry

RAIL = "mpp"


class Entry:
    """pympp's channel store for one payment, holding the one channel's entry from its record."""

    def __init__(self, saved: dict | None = None) -> None:
        self.saved = dict(saved) if saved else None

    def entry(self) -> ChannelEntry | None:
        from mpp.methods.tempo.session.client._store import deserialize_entry

        return deserialize_entry(self.saved) if self.saved is not None else None

    def get(self, key: str) -> ChannelEntry | None:
        from mpp.methods.tempo.session.client._store import entry_key

        found = self.entry()
        return found if found is not None and entry_key(found) == key else None

    def set(self, entry: ChannelEntry) -> None:
        from mpp.methods.tempo.session.client._store import serialize_entry

        mine = self.entry()
        if mine is None or mine.channel_id.lower() == entry.channel_id.lower():
            self.saved = serialize_entry(entry)

    def delete(self, key: str) -> None:
        if self.get(key) is not None:
            self.saved = None


class Naming:
    """Answers an MPP session's transport for the channel in flight: None to pay the challenge, else why not."""

    def __init__(self, entry: Entry, cited: Channel | None) -> None:
        self.entry, self.cited = entry, cited
        self.why: str | None = None

    def refused(self, challenge: Challenge) -> str | None:
        if self.cited is None:
            return None
        e = self.entry.entry()
        if e is None or not e.opened:
            return f'channel {self.cited.id} isn\'t open: pay with channel="new" to open another'
        asked: dict = challenge.request if isinstance(challenge.request, dict) else {}
        raw = asked.get("methodDetails")
        details: dict = raw if isinstance(raw, dict) else {}
        escrow = details.get("escrowContract") or details.get("escrow")
        same = (
            str(asked.get("recipient", "")).lower() == e.descriptor.payee.lower()
            and str(asked.get("currency", "")).lower() == e.descriptor.token.lower()
            and str(details.get("chainId", e.chain_id)) == str(e.chain_id)
            and (escrow is None or str(escrow).lower() == e.escrow.lower())
        )
        if not same:
            return f"channel {self.cited.id}: the seller's challenge names another channel (payee, token or chain)"
        amount = int(str(asked.get("amount") or 0))
        left = e.deposit - e.cumulative_amount
        if amount > left:
            return too_little(self.cited.id, left, amount)
        return None


def max_deposit(entry: Entry, decimals: int) -> str:
    """Return an existing channel's `max_deposit`: its deposit, so pympp tops nothing up."""
    found = entry.entry()
    assert found is not None
    with localcontext(EXACT):  # whatever precision the host set
        return format((Decimal(found.deposit) / (Decimal(10) ** decimals)).normalize(), "f")


def made(url: str, seller: str, entry: Entry, receipts: list[dict]) -> Channel | None:
    """Return a new channel's record from the payment that opened it, or None when none opened."""
    e = entry.entry()
    if e is None or not e.opened:
        return None
    record = Channel(
        id=e.channel_id.lower(),
        rail=RAIL,
        network=f"tempo:{e.chain_id}",
        seller=seller,
        url=url,
        detail={"entry": entry.saved},
    )
    record.deposit = deposit_of(receipts)
    return record


def deposit_of(receipts: list[dict]) -> dict | None:
    """Return the receipt, among a payment's, that escrowed the deposit."""
    return next(
        (
            r
            for r in receipts
            if r["outcome"]["status"] == "escrowed"
            and (r.get("railDetail") or {}).get("sessionAction") in ("open", "topUp")
        ),
        None,
    )


async def close(method: SessionMethod, record: Channel, entry: Entry) -> None:
    """Close the channel at the seller as pympp's own `close()` does, from any process.

    Asks the seller for a challenge with an unpaid request, then sends the close credential `method` signs, for
    what the seller accepted or else what the channel authorized. Raises RuntimeError when the seller refuses; the
    channel stays open.
    """
    import httpx
    from mpp.methods.tempo.session.client import SessionContext

    from ..rails.mpp._session import _session_challenge

    async with httpx.AsyncClient() as plain:  # unpaid: the challenge, then the close; nothing else is paid
        asked = await plain.get(record.url)
        challenge = _session_challenge(asked) if asked.status_code == 402 else None
        if challenge is None:
            raise RuntimeError(f"closing channel {record.id}: {record.url} asked for no session payment to close at")
        e = entry.entry()
        assert e is not None
        amount = _close_amount(challenge, e)
        credential = await method.create_session_credential(
            challenge,
            SessionContext(
                action="close", channel_id=e.channel_id, descriptor=e.descriptor, cumulative_amount_raw=str(amount)
            ),
        )
        target = httpx.URL(record.url).copy_with(fragment=None)
        answer = await plain.post(target, headers={challenge.credential_header: credential})
    if not answer.is_success:
        raise RuntimeError(f"closing channel {record.id}: the seller answered {answer.status_code}")


def _close_amount(challenge: Challenge, e: ChannelEntry) -> int:
    """Return what a close settles: the seller's accepted total if its challenge gives one (capped at what the
    channel authorized), else the channel's own."""
    from mpp.methods.tempo.session.client._state import read_session_snapshot

    details = challenge.request.get("methodDetails") if isinstance(challenge.request, dict) else None
    snapshot = read_session_snapshot(details) if isinstance(details, dict) else None
    if snapshot is None or snapshot.channel_id.lower() != e.channel_id.lower():
        return e.cumulative_amount
    return min(int(snapshot.accepted_cumulative), e.cumulative_amount)
