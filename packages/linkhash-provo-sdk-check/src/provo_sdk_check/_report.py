"""The reports a check returns: one per SDK, and one per live source."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, kw_only=True)
class Finding:
    """One thing a check found: something changed, or a new value to review.

    Attributes:
        what: What Provo reads, for example 'the refusal wording "filtered out by policies"'.
        where: Where in the SDK, or in the server's answer, Provo expects it.
        then: What Provo does with this version.
    """

    what: str
    where: str
    then: str


@dataclass(frozen=True, kw_only=True)
class SdkReport:
    """What `check()` found for one SDK.

    Attributes:
        sdk: The SDK's name, as in `SDKS`, for example "x402" or "stripe".
        installed: The installed version, or None if the SDK isn't installed.
        tested: The version this release of Provo is tested with.
        checked: How many checks ran.
        broken: What Provo reads that this version no longer has. Don't use this version with this Provo yet.
        new: Values this version declares that Provo doesn't know and reads as its default. Worth a look.
        skipped: What couldn't be checked here, and why.
    """

    sdk: str
    installed: str | None
    tested: str
    checked: int = 0
    broken: tuple[Finding, ...] = ()
    new: tuple[Finding, ...] = ()
    skipped: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        """Whether the SDK is installed and nothing Provo reads has changed.

        New values to review don't count against it: Provo reads them as its default.
        """
        return self.installed is not None and not self.broken


@dataclass(frozen=True, kw_only=True)
class LiveReport:
    """What `live()` read from one test account or business.

    Attributes:
        source: "stripe", "lithic", "ucp", or "config" when the credentials couldn't be used.
        account: "test mode", "sandbox", or the business's URL.
        read: What it read, as (kind, how many) pairs, for example ("authorizations", 100).
        new: Labels the server sent that Provo doesn't know.
        error: Why it couldn't read, or None. Never includes a key or what an account holds.
        says: What it found, in a few words, for example "UCP 2026-08-25".
        seen: Every label it read, known ones too, as (where, label, times).
    """

    source: str
    account: str
    read: tuple[tuple[str, int], ...] = ()
    new: tuple[Finding, ...] = ()
    error: str | None = None
    says: str | None = None
    seen: tuple[tuple[str, str, int], ...] = ()

    @property
    def ok(self) -> bool:
        """Whether the source could be read."""
        return self.error is None


def seen(
    counted: dict[str, dict[str, int]], known: dict[str, set], about: dict[str, tuple[str, str, str]]
) -> tuple[tuple[Finding, ...], tuple[tuple[str, str, int], ...]]:
    """Turn the labels a server sent into findings.

    `counted` maps each field to {label: times}. `about` maps each field to (what it is, where Provo reads it, what
    Provo does with a label it doesn't know). Returns the findings for unknown labels, and every label as
    (where, label, times).
    """
    out, every = [], []
    for field, labels in counted.items():
        what, where, then = about[field]
        for label, times in sorted(labels.items()):
            every.append((where, label, times))
            if label not in known[field]:
                out.append(
                    Finding(what=f'the {what} "{label}" (seen {times} time{"s" * (times > 1)})', where=where, then=then)
                )
    return tuple(out), tuple(every)


class Checks:
    """One SDK's results, as its checks find them."""

    checked: int
    broken: list[Finding]
    new: list[Finding]
    skipped: list[str]

    def __init__(self) -> None:
        self.checked, self.broken, self.new, self.skipped = 0, [], [], []

    def need(self, present: bool, what: str, where: str, then: str) -> None:
        """Record a check of something Provo reads, which must still be there."""
        self.checked += 1
        if not present:
            self.broken.append(Finding(what=what, where=where, then=then))

    def review(
        self,
        declared: Iterable[str] | None,
        known: Iterable[str],
        what: str,
        where: str,
        then: str | Callable[[Any], str],
    ) -> None:
        """Record each value the SDK declares that Provo neither maps nor leaves to its default on purpose.

        `what` is formatted with the value; `then` is text, or a function of the value.
        """
        self.checked += 1
        for value in sorted(set(declared or ()) - set(known)):
            self.new.append(
                Finding(what=what.format(value=value), where=where, then=then(value) if callable(then) else then)
            )

    def skip(self, why: str) -> None:
        self.skipped.append(why)

    def report(self, sdk: str, installed: str, tested: str) -> SdkReport:
        return SdkReport(
            sdk=sdk,
            installed=installed,
            tested=tested,
            checked=self.checked,
            broken=tuple(self.broken),
            new=tuple(self.new),
            skipped=tuple(self.skipped),
        )
