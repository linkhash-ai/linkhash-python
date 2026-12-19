"""On the SDK versions Provo is tested with, the checker finds nothing: each SDK installed at its tested version,
nothing Provo reads missing, nothing new to review, nothing left unchecked."""

from provo_sdk_check import SDKS, check


def test_the_tested_sdks_read_as_tested():
    reports = check()
    assert [r.sdk for r in reports] == list(SDKS)
    for r in reports:
        assert r.installed == r.tested, (r.sdk, r.installed)
        assert r.ok and not r.new and not r.skipped, (r.sdk, r.broken, r.new, r.skipped)
        assert r.checked > 5, r.sdk


def test_one_sdk_at_a_time():
    (r,) = check("stripe")
    assert r.sdk == "stripe" and r.ok
