"""Each kind of change a newer SDK can make to what Provo reads is caught: a reworded refusal, a removed class or
name, a field gone, a declared value gone (broken), and a declared value Provo doesn't know (new, to review). Each
test changes the SDK's source in a copy of this environment, as a newer release would, and runs the real checker on
it (sdks.py)."""

import pytest
from sdks import report

from provo_sdk_check import check


def test_a_reworded_refusal(tmp_path):
    r = report(
        tmp_path,
        "x402",
        edits={"x402": [("client_base.py", "filtered out by policies", "removed by policies")]},
    )
    (f,) = r["broken"]
    assert not r["ok"] and f["what"] == 'the refusal wording "filtered out by policies"'
    assert "a payment policy you registered" in f["then"]


def test_a_name_provo_imports_is_gone(tmp_path):
    renamed = ("**/*.py", "PaymentAbortedError", "PaymentCancelledError")  # renamed everywhere, as a release would
    r = report(tmp_path, "x402", edits={"x402": [renamed]})
    assert not r["ok"] and [f["what"] for f in r["broken"]] == ["x402.schemas.errors.PaymentAbortedError"]
    assert r["broken"][0]["where"].startswith("linkhash/provo/rails/x402/")


def test_an_error_class_provo_reads_by_name_is_renamed(tmp_path):
    r = report(tmp_path, "pympp", edits={"mpp": [("**/*.py", "PaymentExpiredError", "PaymentTimedOutError")]})
    assert not r["ok"] and "the error class PaymentExpiredError" in [f["what"] for f in r["broken"]]


def test_a_field_provo_reads_is_renamed(tmp_path):
    field = (
        "schemas/responses.py",
        "    amount: str | None = None\n    extensions",
        "    total: str | None = None\n    extensions",
    )
    r = report(tmp_path, "x402", edits={"x402": [field]})
    (f,) = r["broken"]
    assert f["what"] == "SettleResponse.amount" and "upto" in f["then"]


def test_a_value_provo_maps_is_gone_and_a_new_one_comes(tmp_path):
    reason = ("issuing/_authorization.py", '"spending_controls",', '"velocity_check",')
    r = report(tmp_path, "stripe", edits={"stripe": [reason]})
    assert [f["what"] for f in r["broken"]] == ['the decline reason "spending_controls"']
    assert [(f["what"], f["then"]) for f in r["new"]] == [
        ('the decline reason "velocity_check"', "recorded as failed, counterparty_rejected (POV's default)")
    ]


def test_a_client_call_provo_issues_stripe_tokens_through_is_renamed(tmp_path):
    """stripe-python renames its async raw_request, or the HTTPX client's sync switch: the checkouts' Stripe tokens
    can't be issued, so both are broken."""
    renamed = [
        ("_stripe_client.py", "async def raw_request_async(", "async def raw_request_async_v2("),
        ("_http_client.py", "allow_sync_methods=False,", "sync=False,"),
        ("_http_client.py", "if allow_sync_methods:", "if sync:"),
    ]
    r = report(tmp_path, "stripe", edits={"stripe": renamed})
    broken = {f["what"]: f["then"] for f in r["broken"]}
    assert set(broken) == {"StripeClient.raw_request_async(method_, url_)", "HTTPXClient(timeout, allow_sync_methods)"}
    assert set(broken.values()) == {"Provo can't issue the checkouts' Stripe tokens"}


def test_a_checkout_status_ucp_s_sdk_renames_is_broken_and_its_new_name_to_review(tmp_path):
    """UCP's SDK renames a checkout status Provo reads: its old name is broken, and the new one is to review (Provo
    reads it as open after complete, until resolve() reads one it knows)."""
    renamed = ("models/schemas/shopping/checkout.py", '"complete_in_progress",', '"completing",')
    r = report(tmp_path, "ucp-sdk", edits={"ucp_sdk": [renamed]})
    assert [f["what"] for f in r["broken"]] == ['the checkout status "complete_in_progress"']
    assert [(f["what"], f["then"]) for f in r["new"]] == [
        (
            'the checkout status "completing"',
            "after complete, read as open (settlement_unknown) until resolve() reads one Provo knows",
        )
    ]


def test_web3_renames_the_error_for_a_transaction_a_node_hasn_t_seen(tmp_path):
    """web3 renames TransactionNotFound: Provo would read a node with no answer yet as an outage, so it's broken (a
    name Provo imports, and one it reads by name)."""
    renamed = ("exceptions.py", "class TransactionNotFound(", "class TransactionMissing(")
    r = report(tmp_path, "web3", edits={"web3": [renamed]})
    broken = [f["what"] for f in r["broken"]]
    assert "web3.exceptions.TransactionNotFound" in broken and not r["ok"]


def test_a_new_value_alone_is_to_review_not_broken(tmp_path):
    reason = ("server_base.py", None, '\nERR_BRAND_NEW = "invalid_exact_evm_brand_new"\n')
    r = report(tmp_path, "x402", edits={"x402": [reason]})
    assert r["ok"] and [f["what"] for f in r["new"]] == ['the errorReason "invalid_exact_evm_brand_new"']
    assert "check it can't mean the money moved" in r["new"][0]["then"]


def test_a_new_problem_type(tmp_path):
    held = (
        "errors.py",
        None,
        '\n\nclass PaymentHeldError(PaymentError):\n    type = "https://paymentauth.org/problems/payment-held"\n',
    )
    assert [f["what"] for f in report(tmp_path, "pympp", edits={"mpp": [held]})["new"]] == [
        'the problem type "payment-held"'
    ]


def test_a_new_mandate_limit(tmp_path):
    limit = [
        (
            "sdk/generated/open_payment_mandate.py",
            "class OpenPaymentMandate(BaseModel):",
            "class DailyLimit(BaseModel):\n    amount: int\n\n\nclass OpenPaymentMandate(BaseModel):",
        ),
        (
            "sdk/generated/open_payment_mandate.py",
            "        | PaymentReference\n",
            "        | PaymentReference\n        | DailyLimit\n",
        ),
    ]
    (f,) = report(tmp_path, "ap2", edits={"ap2": limit})["new"]
    assert f["what"] == "the mandate limit DailyLimit" and "check_chain doesn't check it" in f["then"]


def test_a_problem_type_provo_maps_is_gone(tmp_path):
    gone = ("methods/tempo/session/server/_store.py", "/insufficient-balance", "/balance-too-low")
    r = report(tmp_path, "pympp", edits={"mpp": [gone]})
    assert [f["what"] for f in r["broken"]] == ['the problem type "session/insufficient-balance"']


def test_an_sdk_not_installed_is_reported_not_failed(tmp_path):
    r = report(tmp_path, "lithic", missing=("lithic",))
    assert r["installed"] is None and not r["ok"] and not r["broken"] and r["checked"] == 0


def test_checks_that_fail_themselves_are_reported(tmp_path):
    """An SDK whose import fails in a way no check foresaw (here, not ImportError) is reported, not a crash."""
    fails = ("types/__init__.py", None, '\nraise RuntimeError("this build of mcp needs a newer pydantic")\n')
    r = report(tmp_path, "mcp", edits={"mcp": [fails]})
    assert not r["ok"] and r["broken"][0]["what"] == (
        "the checks themselves (RuntimeError: this build of mcp needs a newer pydantic)"
    )


def test_an_unknown_sdk_name():
    with pytest.raises(ValueError, match="unknown SDK nope"):
        check("nope")


def test_a_refusal_worded_anew_is_reported_with_what_provo_records(tmp_path):
    added = (
        "methods/tempo/client.py",
        None,
        "\n\ndef _refuse_anew(amount):\n"
        '    if amount:\n        raise ValueError(f"Tempo charge amount {amount} is not allowed by the new cap")\n'
        '    raise ValueError(f"Brand new refusal of {amount}")\n',
    )
    r = report(tmp_path, "pympp", edits={"mpp": [added]})
    assert r["ok"]  # a new wording is to review, not broken
    found = {f["what"]: f["then"] for f in r["new"]}
    assert found == {
        'the refusal wording "Brand new refusal of {}"': (
            "recorded as failed, validation_failed (Provo's default): check it isn't a limit of yours, or can't pay"
        ),
        'the refusal wording "Tempo charge amount {} is not allowed by the new cap"': (
            "recorded as policy_blocked: outside the method's allowed chains, currencies or origins"
        ),
    }
