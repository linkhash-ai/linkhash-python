"""What a decision request and a block's receipt both carry: the purpose's fields, the mandate's, and the
attempt's number."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...spec import personal as personals
from ...spec.personal_plain import PlainPersonal

if TYPE_CHECKING:
    from linkhash.core.signing import RecordSigner

    from ._block_state import BlockState


def _purpose_fields(state: BlockState, signer: RecordSigner | None) -> dict:
    """Return the intent's purpose fields, made once per block by the call's `personal`.

    That is `{"purposeHash": ...}`, plus the purpose as written when the config asks for it raw. What `personal`
    keeps beside the receipt goes on the state. It may salt with the receipt key, so it needs the block's signer."""
    if state.purpose_fields is not None:
        return state.purpose_fields
    purpose = state.purpose
    if purpose is None:
        return {"purposeHash": None}
    if signer is None:  # no receipt key here yet: the receipt's own signer makes them
        return {"purposeHash": None}
    fields, beside = personals.purpose_fields(state.personal or PlainPersonal(), purpose, signer, state.key)
    state.purpose_fields = fields
    if beside is not None:
        if state.beside is None:
            state.beside = {}
        state.beside[personals.PURPOSE] = beside
    return fields


def _mandate_field(state: BlockState, signer: RecordSigner) -> str | None:
    """Return the receipt's intent.mandate, made once per block by the call's `personal`, or None.

    `personal` keeps the block's AP2 presentation inside the receipt or beside it; what it keeps beside goes on the
    state. intent.mandateRef is the block's either way."""
    if state.mandate_field_made:
        return state.mandate_field
    presentation = state.mandate_token if state.mandate_ref else None
    if presentation is None:
        return None
    field, beside = personals.mandate_fields(state.personal or PlainPersonal(), presentation, signer, state.key)
    state.mandate_field, state.mandate_field_made = field, True
    if beside is not None:
        if state.beside is None:
            state.beside = {}
        state.beside[personals.MANDATE] = beside
    return field


def _attempt_no(state: BlockState) -> int:
    """This block's attempt number in its pay() call (1, 2, 3… in the order tried), given when it makes its first
    receipt; 1 for a block of your own."""
    if state.attempt_no is None:
        call = state.call
        state.attempt_no = call.next_attempt() if call is not None else 1
    return state.attempt_no
