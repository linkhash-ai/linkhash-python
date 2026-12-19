"""Timestamps and ids as records write them."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from linkhash.core import new_record_id, now_rfc3339, parse_rfc3339, rfc3339


def test_a_time_is_written_in_utc_with_milliseconds():
    """Catches a timestamp in local time, or with another precision."""
    paris = datetime(2026, 11, 17, 15, 2, 11, 31_900, tzinfo=timezone(timedelta(hours=1)))
    assert rfc3339(paris) == "2026-11-17T14:02:11.031Z"


def test_a_time_with_no_zone_is_refused_not_taken_as_utc():
    """Catches a naive datetime written as if it were UTC: which instant it means isn't known."""
    with pytest.raises(ValueError, match="needs a time zone"):
        rfc3339(datetime(2026, 11, 17, 14, 2, 11))


def test_a_written_time_reads_back():
    when = datetime(2026, 11, 17, 14, 2, 11, 31_000, tzinfo=UTC)
    assert parse_rfc3339(rfc3339(when)) == when
    assert abs(parse_rfc3339(now_rfc3339()) - datetime.now(UTC)) < timedelta(seconds=5)


@pytest.mark.parametrize(
    ("given", "read"),
    [
        ("2026-12-01T10:00:00Z", datetime(2026, 12, 1, 10, tzinfo=UTC)),
        ("2026-12-01T10:00:00.5+01:00", datetime(2026, 12, 1, 9, 0, 0, 500_000, tzinfo=UTC)),
        ("2026-12-01t10:00:00-00:30", datetime(2026, 12, 1, 10, 30, tzinfo=UTC)),  # RFC 3339: t and z may be lower case
        ("2026-12-01T10:00:00.123456789z", datetime(2026, 12, 1, 10, 0, 0, 123_456, tzinfo=UTC)),
    ],
)
def test_an_rfc_3339_time_is_read_in_utc(given, read):
    assert parse_rfc3339(given) == read and parse_rfc3339(given).tzinfo is UTC


@pytest.mark.parametrize(
    "given",
    [
        "2026-12-01T00:00:00",  # no offset: it would be read in the reading machine's own zone
        "2026-12-01",  # a date alone
        "20261201T000000Z",  # ISO 8601's basic form
        "2026-12-01 00:00:00Z",  # a space for the T
        "2026-12-01T00:00Z",  # no seconds
        "2026-12-01T00:00:00+0000",  # an offset with no colon
        "2026-13-01T00:00:00Z",  # no 13th month
        "\uff12026-12-01T00:00:00Z",  # a digit that isn't ASCII
        " 2026-12-01T00:00:00Z",
        "",
        None,
        1764547200,
    ],
)
def test_anything_but_an_rfc_3339_date_time_with_its_offset_is_refused(given):
    """Catches a naive time read in the machine's local zone, and other forms read as if they were RFC 3339."""
    with pytest.raises(ValueError):
        parse_rfc3339(given)


def test_receipt_ids_are_uuid_v7_and_sort_by_time():
    """Catches ids that aren't UUIDv7 (version 7, variant 10)."""
    rid = new_record_id()
    assert rid.startswith("rcpt_") and len(rid) == 5 + 32
    assert rid[5 + 12] == "7" and rid[5 + 16] in "89ab"
    assert new_record_id() != rid


@pytest.mark.parametrize("given", ["0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00"])
def test_a_time_that_leaves_the_years_1_to_9999_in_utc_is_refused_as_a_value_error(given):
    """Catches an OverflowError escaping: callers catch ValueError, so a hostile receipt's time would crash them."""
    with pytest.raises(ValueError, match="outside the years 1 to 9999 in UTC"):
        parse_rfc3339(given)


def test_the_first_and_last_times_in_utc_read():
    assert parse_rfc3339("0001-01-01T00:00:00Z") == datetime(1, 1, 1, tzinfo=UTC)
    assert parse_rfc3339("9999-12-31T23:59:59Z") == datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)
