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

    The rails ask it only when `checks` (or `is_remote`) is true. Its methods are called from the rails' own code,
    never by the agent's.
    """

    @property
    def is_remote(self) -> bool:
        """Whether the vault holds the paying keys away from the agent, so the config names none."""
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


def checking(vault: object) -> VaultChecks | None:
    """Return the vault, when it checks each payment once signed; else None."""
    return vault if isinstance(vault, VaultChecks) and vault.checks else None


def holds_the_keys(vault: object) -> bool:
    """Return whether the vault holds the paying keys away from the agent."""
    return isinstance(vault, VaultChecks) and vault.is_remote


def countersigned(vault: object, receipt: Receipt | dict, resolves: Receipt | dict | None = None) -> dict:
    """Return the receipt with the vault's settled countersignature, when the vault gives one; else as it is."""
    return vault.countersign(receipt, resolves) if isinstance(vault, VaultChecks) else as_dict(receipt)


def remembered(vault: object, deposit_receipt: Receipt | dict) -> bool:
    """Have the vault learn a channel's deposit, when it keeps channels; return whether it took it."""
    return isinstance(vault, VaultChecks) and vault.remember_channel(deposit_receipt)
