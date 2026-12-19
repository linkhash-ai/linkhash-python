"""provo-sdk-check: what it prints, and how it exits."""

import json

import pytest
from sdks import changed

from provo_sdk_check.cli import main


def test_on_the_tested_sdks_everything_is_ok(capsys):
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "x402 2.28.0: ok" in out and "stripe 17.0.0: ok" in out and "not checked here" not in out
    assert "ACP has no SDK: Provo reads its checkouts as ACP 2026-04-17 defines them." in out
    assert "ucp-sdk 0.5.0: ok" in out  # UCP is read through its SDK


def test_json_output_lists_each_sdk_asked_for_and_no_live_checks(capsys):
    assert main(["--json", "x402", "mcp"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["live"] == []  # no live checks asked for
    assert [(r["sdk"], r["ok"], r["broken"], r["new"]) for r in out["sdks"]] == [
        ("x402", True, [], []),
        ("mcp", True, [], []),
    ]


def test_a_change_provo_can_t_read_fails_with_what_and_why(tmp_path):
    renamed = (
        "schemas/responses.py",
        "    transaction: str\n    network: Network",
        "    tx: str\n    network: Network",
    )
    done = changed(tmp_path, "x402", edits={"x402": [renamed]})
    assert done.returncode == 1, done.stderr
    assert "x402 2.28.0: 1 change(s) Provo can't read" in done.stdout
    assert "  - SettleResponse.transaction, in x402.schemas.SettleResponse" in done.stdout
    assert "    then: a settled payment names no transaction: settlement_unknown" in done.stdout
    assert "keep the version Provo is tested with" in done.stdout


def test_a_name_provo_imports_that_is_gone_says_the_file_that_imports_it(tmp_path):
    renamed = ("**/*.py", "PaymentAbortedError", "PaymentCancelledError")
    done = changed(tmp_path, "x402", edits={"x402": [renamed]})
    assert done.returncode == 1, done.stderr
    assert "  - x402.schemas.errors.PaymentAbortedError, in linkhash/provo/rails/x402/" in done.stdout
    assert "in imported by" not in done.stdout


def test_an_extra_not_installed_is_not_checked_and_says_what_to_install(tmp_path):
    """x402 installed without its tvm, svm and httpx extras, as a user paying on EVM through requests may: what
    Provo imports from those parts isn't a change, it's not checked, and the checker says which extra checks it."""
    done = changed(tmp_path, "x402", missing=("pytoniq", "pytoniq_core", "solders", "httpx"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "x402 2.28.0: ok" in done.stdout and "change(s)" not in done.stdout
    for extra in ("x402[tvm]", "x402[svm]", "x402[httpx]"):
        assert f"name(s) Provo imports from x402 need {extra}, which isn't installed" in done.stdout
    assert "tvm's token table (x402.mechanisms.tvm.default_assets) needs x402[tvm]" in done.stdout


def test_new_values_pass_unless_strict(tmp_path):
    reason = ("server_base.py", None, '\nERR_BRAND_NEW = "brand_new_reason"\n')
    done = changed(tmp_path / "a", "x402", edits={"x402": [reason]})
    assert done.returncode == 0 and "1 new value(s) Provo reads as its default, to review" in done.stdout
    assert changed(tmp_path / "b", "x402", "--strict", edits={"x402": [reason]}).returncode == 1


def test_a_usage_error_exits_2(capsys):
    with pytest.raises(SystemExit) as e:
        main(["nope"])
    assert e.value.code == 2 and "unknown SDK nope" in capsys.readouterr().err


def test_version_prints_the_installed_version(capsys):
    """Catches a --version that is missing, or that names another package's version."""
    from importlib.metadata import version

    with pytest.raises(SystemExit) as stopped:
        main(["--version"])
    assert stopped.value.code == 0
    assert capsys.readouterr().out.strip() == f"provo-sdk-check {version('linkhash-provo-sdk-check')}"
