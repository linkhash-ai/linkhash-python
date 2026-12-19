"""How a personal value becomes receipt content: the `Personal` interface, which `setup(personal=...)` takes.

A receipt is read by anyone it is shown to, so a personal value never goes in as written unless the caller says so.
The library's own implementations are `PlainPersonal` (the default) and `SaltedPersonal`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from linkhash.core.signing import RecordSigner

__all__ = [
    "MANDATE",
    "MAX_PURPOSE",
    "PURPOSE",
    "Personal",
    "check_purpose",
]

PURPOSE = "purpose"
MANDATE = "mandate"
MAX_PURPOSE = 1024  # characters: a purpose is a short note, not a document
# The intent's own fields, which a purpose's fields may not replace.
_INTENT_FIELDS = frozenset({"to", "maxMoney", "mandateRef", "mandate"})


@runtime_checkable
class Personal(Protocol):
    """How a personal value becomes receipt content. `setup(personal=...)` takes one; `PlainPersonal` is the default."""

    def kept(
        self, kind: str, value: str, signer: RecordSigner, *, idempotency_key: str
    ) -> tuple[dict, dict | str | None]:
        """Turn one personal value into the receipt's fields for it, and what to keep beside the receipt.

        What is kept beside goes outside the receipt and its hash, in `receipt.beside[kind]`.

        Args:
            kind: What the value is. "purpose" is the purpose given to `pay(purpose=...)`. "mandate" is the AP2
                presentation a payment was made under, as `intent.mandate` carries it.
            value: The value as given.
            signer: The receipt signer, for an implementation that salts with it.
            idempotency_key: The payment's idempotency key, for an implementation that salts each payment apart.

        Returns:
            `(in_receipt, beside)`. For "purpose", `in_receipt` is the intent's fields and must hold `purposeHash` (a
            string or None); `beside` is a dict or None. For "mandate", `in_receipt` is
            `{"mandate": the presentation or None}` and `beside` is the presentation or None.
        """
        ...


def check_purpose(purpose: object) -> str | None:
    """Return the purpose as given, or None.

    Args:
        purpose: What the payment is for, in the payer's words, or None.

    Raises:
        ValueError: The purpose isn't a non-empty string of at most `MAX_PURPOSE` characters.
    """
    if purpose is None:
        return None
    if not isinstance(purpose, str) or not purpose.strip() or len(purpose) > MAX_PURPOSE:
        raise ValueError(f"purpose: a non-empty string of at most {MAX_PURPOSE} characters, or None")
    return purpose


def check_personal(personal: object) -> Personal:
    """Return `personal` if it implements `Personal`.

    Raises:
        TypeError: It doesn't.
    """
    if not isinstance(personal, Personal):
        raise TypeError(
            "personal: an object with kept(kind, value, signer, *, idempotency_key) -> (in_receipt, beside)"
        )
    return personal


def purpose_fields(
    personal: Personal, purpose: str, signer: RecordSigner, idempotency_key: str
) -> tuple[dict, dict | None]:
    """Return what `personal` makes of a purpose, checked: the intent's fields, and what to keep beside the receipt.

    Raises:
        ValueError: The fields lack `purposeHash`, set one of the intent's own fields, or have the wrong types.
    """
    made = personal.kept(PURPOSE, purpose, signer, idempotency_key=idempotency_key)
    if not isinstance(made, tuple) or len(made) != 2:
        raise ValueError("personal.kept: returns (in_receipt, beside)")
    fields, beside = made
    if not isinstance(fields, dict) or not all(isinstance(k, str) for k in fields) or "purposeHash" not in fields:
        raise ValueError("personal.kept: in_receipt is a dict of the intent's fields, with purposeHash")
    if fields["purposeHash"] is not None and not isinstance(fields["purposeHash"], str):
        raise ValueError("personal.kept: purposeHash is a string, or None")
    if _INTENT_FIELDS & set(fields):
        raise ValueError(f"personal.kept: in_receipt can't set {', '.join(sorted(_INTENT_FIELDS & set(fields)))}")
    if beside is not None and not isinstance(beside, dict):
        raise ValueError("personal.kept: beside is a dict, or None")
    return dict(fields), beside


def mandate_fields(
    personal: Personal, presentation: str, signer: RecordSigner, idempotency_key: str
) -> tuple[str | None, str | None]:
    """Return what `personal` makes of an AP2 presentation, checked: (`intent.mandate`, what to keep beside).

    Each is the presentation as given, or None.

    Raises:
        ValueError: `personal.kept` returned anything else.
    """
    made = personal.kept(MANDATE, presentation, signer, idempotency_key=idempotency_key)
    if not isinstance(made, tuple) or len(made) != 2:
        raise ValueError("personal.kept: returns (in_receipt, beside)")
    fields, beside = made
    if not isinstance(fields, dict) or set(fields) != {"mandate"}:
        raise ValueError('personal.kept: in_receipt for a mandate is {"mandate": the presentation, or None}')
    if fields["mandate"] not in (presentation, None):
        raise ValueError("personal.kept: intent.mandate is the presentation as given, or None")
    if beside not in (presentation, None):
        raise ValueError("personal.kept: beside, for a mandate, is the presentation as given, or None")
    return fields["mandate"], beside
