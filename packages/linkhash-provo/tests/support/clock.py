"""The one clock fake the tests may use: `slept`, a fixture that fakes time.sleep only. Each wait is recorded
instead of slept, so a test runs at once and can check the schedule it waited on (slept == [1.0, 2.0, 4.0]).
Times a receipt records come from its caller or are read off the receipt; nothing else of the clock is faked. So a
break that shows only once the clock has moved on is waited for, for real: into_the_next_second(); and two steps that
must fall within one minute start clear of its end: clear_of_the_minute_s_end()."""

import time

import pytest

_SLEEP = time.sleep  # the real one, even while slept fakes it


def into_the_next_second() -> None:
    """Wait, for real, until the clock's next whole second has begun (at most a second): for a break that shows only
    once it has, such as a time stamped twice, which then reads a second apart (receipts stamp whole seconds)."""
    _SLEEP(1.01 - time.time() % 1)


def clear_of_the_minute_s_end(margin: float = 1.0) -> None:
    """Wait, for real, into the next minute when less than margin seconds are left of this one (at most margin
    seconds, and only then): for two steps a moment apart that must fall within one minute."""
    left = 60 - time.time() % 60
    if left < margin:
        _SLEEP(left + 0.01)


@pytest.fixture
def slept(monkeypatch) -> list[float]:
    waits: list[float] = []
    monkeypatch.setattr(time, "sleep", waits.append)
    return waits
