"""A card issuer for the card rail, held by a vault: the client sends the vault the engine's approval of the
purchase and the amount, and gets back a card for it. The agent never holds the issuer's key.

    cards = Cards(signer, keys.card_issuer("corp-card"), policy=limits)        # keys = provo.vault(url=…, policy=…)
    with provo.payment(...):
        card = cards.issue(Money("12.00", "USD"), merchant="Acme")   # a card from the vault, for this purchase

The card's number and CVC come back with the card, for the agent's checkout, and are held in memory only until
reveal() hands them over. What the card rail reads of the card afterwards (its charges, for the receipt) it asks the
vault for, under the same approval: the one the card came with here, or, in another process (a resolve() days later),
the one its receipt carries (remember()). The client asks for a card for each purchase: use() of an earlier card
isn't offered through a vault, unless the instrument is one predefined card (allowed with a warning): use() of that
card sends the vault the card's id with the purchase's amount.
"""

from __future__ import annotations

from dataclasses import fields
from typing import TYPE_CHECKING, Any

from linkhash.core.decision_tokens import read as read_token
from linkhash.core.errors import PolicyServiceError
from linkhash.core.services.protocol import RemoteVault

from ...rails.card._common import CardView, Charge
from ...spec.error_codes import ErrorCode
from ._approval import approved, checked, kept

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ...rails.card.lithic import LithicIssuer
    from ...rails.card.stripe import StripeIssuer

KIND = "card"


def _adapter(name: str) -> StripeIssuer | LithicIssuer:
    """The library's own adapter for the issuer, with no client: for what it says of itself (its name, its card ids)."""
    if name == "stripe":
        from ...rails.card.stripe import StripeIssuer

        return StripeIssuer(None)
    if name == "lithic":
        from ...rails.card.lithic import LithicIssuer

        return LithicIssuer(None, issuing=True)
    raise PolicyServiceError(f"the vault mints cards with an issuer Provo has no adapter for: {name!r}")


def _charge(c: dict) -> Charge:
    code = c.get("decline_code")
    return Charge(**{**_known(Charge, c), "decline_code": ErrorCode(code) if code else None})


def _card(c: dict) -> CardView:
    return CardView(**_known(CardView, c))


def _known(kind: type[CardView] | type[Charge], given: dict) -> dict:
    """What the vault said that this library reads. A newer vault may say more, which is left out."""
    return {f.name: given[f.name] for f in fields(kind) if f.name in given}


class VaultIssuer:
    """The card rail's Issuer, with the issuer's key in a vault."""

    read_once_limited = True  # the vault reads a card under an approval it opened the card for: use() limits it first

    def __init__(self, remote: RemoteVault, instrument: str) -> None:
        self.remote, self.instrument = remote, instrument
        found = remote.key_of(instrument, KIND)
        self._own = _adapter(str(found.get("issuer")))
        self._holder = found.get("holder")
        self.name, self.label, self.lock_hint = self._own.name, self._own.label, self._own.lock_hint
        self.read_lag, self.refused_key, self.unavailable = (
            self._own.read_lag,
            self._own.refused_key,
            self._own.unavailable,
        )
        self._approvals: dict[str, tuple] = {}  # card id -> (token, claims, intent, offer): what it was minted under
        self._revealed: dict[str, tuple] = {}  # card id -> (number, cvc), until reveal() hands them over

    @property
    def holder(self) -> str | None:
        return self._holder

    def check_card_id(self, card_id: str) -> None:
        self._own.check_card_id(card_id)

    def check_issue(self, currency: str, categories: Sequence[str] | None) -> None:
        self._own.check_issue(currency, categories)

    def create(self, *, minor: int, currency: str, categories: Sequence[str] | None, key: str) -> CardView:
        return self._authorized(minor=minor, currency=currency, categories=categories)

    def _authorized(
        self, *, minor: int, currency: str, categories: Sequence[str] | None, predefined: str | None = None
    ) -> CardView:
        """The card the vault minted (or, predefined: opened) for the payment being made, checked before use."""
        token, claims, found = approved()
        body = {
            "kind": KIND,
            "token": token,
            "intent": found.intent,
            "offer": found.offer,
            "card": {"minor": minor, "currency": currency, "categories": list(categories) if categories else None},
            **({"predefined": predefined} if predefined else {}),
        }
        answer = self.remote.authorize(body, claims)
        kept(self.remote, KIND, token, claims, answer)
        card = _card(answer["card"])
        # checked before the agent is given it: the card the vault minted for this approval, or none
        checked(
            self.remote,
            KIND,
            {"card": body["card"], "reference": card.id, **({"predefined": predefined} if predefined else {})},
        )
        self._approvals[card.id] = (token, claims, found.intent, found.offer)
        self._revealed[card.id] = (answer.get("number"), answer.get("cvc"))  # none for a predefined card: the agent's
        return card

    def remember(self, receipt: dict) -> None:
        """The approval a receipt's card was minted under, from the receipt itself (its card, intent, offer and the
        engine's allow), so a later process can read the card through the vault."""
        card_id = (receipt.get("railDetail") or {}).get("cardId")
        decisions = (receipt.get("verdict") or {}).get("decisions") or ()
        token = next(
            (
                d.get("decisionToken")
                for d in reversed(decisions)
                if d.get("kind") == "allow" and d.get("policyMode") == "enforce" and d.get("decisionToken")
            ),
            None,
        )
        if not card_id or token is None or card_id in self._approvals:
            return
        try:
            claims = read_token(token)[1]
        except ValueError:
            return
        self._approvals[str(card_id)] = (token, claims, receipt.get("intent"), receipt.get("offer"))

    def reveal(self, card_id: str) -> tuple[str | None, str | None]:
        return self._revealed.pop(card_id, (None, None))

    def limit_to(self, card_id: str, *, minor: int, categories: Sequence[str] | None) -> CardView:
        """use() of the instrument's one predefined card: sends the vault the card's id with this purchase's amount
        and categories, and returns the card as the vault answers it. Other cards come from issue()."""
        _, _, found = approved()
        currency = str(((found.offer or {}).get("amount") or {}).get("currency") or "").lower()
        return self._authorized(minor=minor, currency=currency, categories=categories, predefined=card_id)

    def _read(self, card_id: str, what: str, **more: Any) -> dict:
        minted = self._approvals.get(card_id)
        if minted is None:
            raise PolicyServiceError(f"card {card_id} wasn't minted through this vault here: its approval isn't known")
        token, claims, intent, offer = minted
        return self.remote.read(
            {"kind": KIND, "token": token, "intent": intent, "offer": offer, "read": what, **more}, claims
        )

    def card(self, card_id: str) -> CardView:
        return _card(self._read(card_id, "card")["card"])

    def charges(self, card_id: str, since: int | None) -> list[Charge]:
        return [_charge(c) for c in self._read(card_id, "charges", since=since)["charges"]]

    def charge(self, charge_id: str) -> Charge:
        """One charge, asked of the vault under the approval of each card known here, the card remembered last
        first, until one answers it."""
        for card_id in reversed(list(self._approvals)):
            try:
                return _charge(self._read(card_id, "charge", charge=charge_id)["charge"])
            except PolicyServiceError:
                continue
        raise PolicyServiceError(f"charge {charge_id} isn't on a card minted through this vault that is known here")

    def close(self, card_id: str) -> None:
        self._read(card_id, "close")

    def refunds(self, settled: dict, receipts: list[dict]) -> list[tuple[str, int]]:
        self.remember(settled)
        card_id = (settled.get("railDetail") or {}).get("cardId")
        return [tuple(r) for r in self._read(str(card_id), "refunds", settled=settled, receipts=receipts)["refunds"]]

    def disputes(self, settled: dict) -> list[tuple[str, str, int | None]]:
        self.remember(settled)
        card_id = (settled.get("railDetail") or {}).get("cardId")
        return [tuple(d) for d in self._read(str(card_id), "disputes", settled=settled)["disputes"]]
