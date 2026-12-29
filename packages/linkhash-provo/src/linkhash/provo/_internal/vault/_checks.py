"""What the rails ask of a vault as they pay (`VaultChecks`), and how they ask one: with no vault, they go on as
without."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from ...spec.receipt import as_dict

if TYPE_CHECKING:
    from ...spec.receipt import Receipt


@runtime_checkable
class VaultChecks(Protocol):
    """A vault the rails ask as they pay: what `vault()` makes.

    The rails ask it only when `checks` (or `signs_for_agent`) is true. Its methods are called from the rails' own code,
    never by the agent's.
    """

    @property
    def signs_for_agent(self) -> bool:
        """Whether the vault signs payments for the agent, so the config names no paying key. It countersigns either
        way."""
        ...

    @property
    def checks(self) -> bool:
        """Whether the vault checks each payment after it is signed and before it is sent."""
        ...

    def prepare(self, rail: str) -> None:
        """Prepare a rail's SDK so the vault can read what it signs. Called once as a rail is attached.

        Args:
            rail: The rail being attached.
        """
        ...

    def pays_through(self, method: object) -> bool:
        """Return whether an MPP client method pays through this vault (its account or token maker is the vault's).

        Args:
            method: The pympp client method.
        """
        ...

    def check_x402(self, requirements: Any, payload: dict, *, deposit_channel: str | None = None) -> None:
        """Check an x402 payment after it is signed and before it is sent.

        Args:
            requirements: The SDK's selected payment requirements.
            payload: What the scheme signed.
            deposit_channel: The channel a deposit made in this block opens.

        Raises:
            NotSent: The vault won't have it sent.
        """
        ...

    async def acheck_x402(self, requirements: Any, payload: dict, *, deposit_channel: str | None = None) -> None:
        """Check an x402 payment as `check_x402()` does, for a payment made on an event loop.

        Args:
            requirements: The SDK's selected payment requirements.
            payload: What the scheme signed.
            deposit_channel: The channel a deposit made in this block opens.

        Raises:
            NotSent: The vault won't have it sent.
        """
        ...

    def check_tempo(self, transaction: Any) -> None:
        """Check a Tempo transaction signed in this process, before pympp sends it.

        Args:
            transaction: The signed transaction.

        Raises:
            NotSent: The vault won't have it sent.
        """
        ...

    def countersign(self, receipt: Receipt | dict, resolves: Receipt | dict | None = None) -> dict:
        """Return the receipt with the vault's settled countersignature added, or its mismatch marked.

        Returns the receipt as it is when it isn't settled or the vault can't tell yet. Never raises for the
        vault's answer.

        Args:
            receipt: The receipt.
            resolves: The receipt that carries the approval, when this one carries none: one that `resolve()` wrote,
                or a channel's claim under its deposit.

        Returns:
            The receipt, as a dict.
        """
        ...

    def remember_channel(self, deposit_receipt: Receipt | dict) -> bool:
        """Learn a channel's deposit from its receipt, so this process can sign and check the channel's vouchers.

        Args:
            deposit_receipt: The deposit's receipt.

        Returns:
            Whether the vault took it as a deposit's receipt.
        """
        ...


# what recognised() names when an object lacks it
ASKED = (
    "signs_for_agent", "checks", "prepare", "pays_through", "check_x402", "acheck_x402", "check_tempo", "countersign",
    "remember_channel",
)  # fmt: skip


def recognised(vault: object) -> VaultChecks | None:
    """Return the vault given, or None when none was.

    Anything else is refused, never taken for no vault: its payments would go out unchecked.

    Raises:
        TypeError: It isn't a vault this version of the library can ask.
    """
    if vault is None or isinstance(vault, VaultChecks):
        return vault
    lacking = ", ".join(name for name in ASKED if not hasattr(vault, name))
    raise TypeError(
        f"vault= takes what provo.vault() made, and this is a {type(vault).__name__}: it lacks "
        f"{lacking}, which this version of linkhash-provo asks a vault, so its payments would go out unchecked"
    )


def checking(vault: object) -> VaultChecks | None:
    """Return the vault, when it checks each payment once signed; else None. Raises as `recognised()` does."""
    found = recognised(vault)
    return found if found is not None and found.checks else None


def signs_for_agent(vault: object) -> bool:
    """Return whether the vault signs payments for the agent. Raises as `recognised()` does."""
    found = recognised(vault)
    return found is not None and found.signs_for_agent


def countersigned(vault: object, receipt: Receipt | dict, resolves: Receipt | dict | None = None) -> dict:
    """Return the receipt with the vault's settled countersignature, when the vault gives one; else as it is.

    Raises as `recognised()` does.
    """
    found = recognised(vault)
    return as_dict(receipt) if found is None else found.countersign(receipt, resolves)


def remembered(vault: object, deposit_receipt: Receipt | dict) -> bool:
    """Have the vault learn a channel's deposit, when it keeps channels; return whether it took it.

    Raises as `recognised()` does.
    """
    found = recognised(vault)
    return found is not None and found.remember_channel(deposit_receipt)
