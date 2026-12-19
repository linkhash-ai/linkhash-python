"""Live checks, against local servers reached as the real ones are (the config's card.<issuer>.base_url, a business's
URL), through live() and the command: what each reads (lists only: nothing is ever written), what it reports (the
labels a server sent that Provo doesn't know, counted, never what the account holds), and that a credential that
isn't a test one is refused before anything is asked."""

import json
import re
from pathlib import Path

import pytest
import servers

from provo_sdk_check import live
from provo_sdk_check.cli import main

KEY = "sk_test_never_shown_0123"


@pytest.fixture
def started():
    """Starts a local server (tests/servers.py), closed after the test."""
    up = []

    def start(server):
        up.append(server)
        return server

    yield start
    for server in up:
        server.close()


def auth(status, *reasons, types=()):
    return {
        "id": "iauth_1",
        "object": "issuing.authorization",
        "status": status,
        "approved": False,
        "amount": 123456,  # what the account holds is never reported
        "merchant_data": {"name": "A Real Merchant"},
        "request_history": [{"approved": False, "reason": r} for r in reasons],
        "transactions": [{"object": "issuing.transaction", "type": t} for t in types],
    }


def tx(status, result, *detailed):
    event = {
        "type": "AUTHORIZATION",
        "result": result,
        "detailed_results": list(detailed),
        "effective_polarity": "DEBIT",
    }
    return {"token": "t", "status": status, "result": result, "events": [event], "amount": 999}


def config(tmp_path, card) -> str:
    """A config of test credentials for the card issuers given ({issuer: its section}), as provo.json has them: Stripe's
    account with Issuing on (stripe.issuing), and Lithic's."""
    providers = {name: ({**section, "issuing": {}} if name == "stripe" else section) for name, section in card.items()}
    path = tmp_path / "provo.test.json"
    path.write_text(json.dumps({"agent": {"name": "a"}, **providers, "x402": {"never": "read"}}))
    return str(path)


def key_file(tmp_path, name, value) -> str:
    (tmp_path / "keys").mkdir(exist_ok=True)
    (tmp_path / "keys" / name).write_text(value)
    return f"keys/{name}"  # relative: from the config's folder


def at_stripe(tmp_path, server, key=KEY):
    return {"stripe": {"secret_key": key_file(tmp_path, "stripe.key", key), "base_url": server.url}}


def test_stripe_reports_each_label_its_test_mode_sent_that_provo_doesn_t_know(tmp_path, started):
    s = started(
        servers.Stripe(
            {
                "authorizations": [
                    auth("closed", "spending_controls"),
                    auth("closed", "authorization_controls"),  # Stripe still sends it, though it doesn't declare it
                    auth("pending", "velocity_check", types=["capture"]),
                    auth("frozen", "velocity_check"),
                ],
                "disputes": [
                    {"object": "issuing.dispute", "status": "won"},
                    {"object": "issuing.dispute", "status": "appealed"},
                ],
                "cards": [
                    {
                        "object": "issuing.card",
                        "status": "active",
                        "spending_controls": {"spending_limits": [{"amount": 500, "interval": "per_authorization"}]},
                    }
                ],
            }
        )
    )
    (r,) = live(config(tmp_path, at_stripe(tmp_path, s)))
    assert r.ok and r.read == (("authorizations", 4), ("disputes", 2), ("cards", 1))
    assert [f.what for f in r.new] == [
        'the decline reason "velocity_check" (seen 2 times)',
        'the authorization status "frozen" (seen 1 time)',
        'the dispute status "appealed" (seen 1 time)',
    ]
    assert r.new[0].then == "recorded as failed, counterparty_rejected (POV's default)"
    reasons = {label: times for where, label, times in r.seen if where == "authorizations' request_history.reason"}
    assert reasons == {"authorization_controls": 1, "spending_controls": 1, "velocity_check": 2}  # known ones too
    assert {m for m, _, _ in s.seen} == {"GET"} and {a for *_, a in s.seen} == {f"Bearer {KEY}"}  # read-only
    assert "123456" not in repr(r) and "Merchant" not in repr(r)


def test_stripe_that_can_t_be_read_says_why_never_the_key(tmp_path, started):
    s = started(servers.Stripe(status=401, error=f"Invalid API Key provided: {KEY[:12]}***"))
    (r,) = live(config(tmp_path, at_stripe(tmp_path, s)))
    assert r.error == "Stripe refused the key" and KEY[:12] not in repr(r)


def test_a_scan_reads_at_most_limit_of_each(tmp_path, started):
    s = started(servers.Stripe({"authorizations": [auth("closed", "spending_controls")] * 5}))
    (r,) = live(config(tmp_path, at_stripe(tmp_path, s)), limit=3)
    assert r.read[0] == ("authorizations", 3)


def test_lithic_reports_each_label_its_sandbox_sent_that_provo_doesn_t_know(tmp_path, started):
    server = started(
        servers.Lithic(
            {
                "transactions": [
                    tx("DECLINED", "DECLINED", "CARD_SPEND_LIMIT_EXCEEDED"),
                    tx("DECLINED", "BRAND_NEW_RESULT", "BRAND_NEW_DETAIL"),
                    tx("SETTLED", "APPROVED", "APPROVED"),
                ],
                "disputes": [{"token": "d", "status": "NEW"}],  # open on purpose: known
                "cards": [{"token": "c", "state": "OPEN"}],
            }
        )
    )
    card = {"lithic": {"api_key": key_file(tmp_path, "l.key", "lk"), "environment": "sandbox", "base_url": server.url}}
    (r,) = live(config(tmp_path, card))
    assert r.ok and r.read == (("transactions", 3), ("disputes", 1), ("cards", 1))
    assert [f.what for f in r.new] == [
        'the transaction result "BRAND_NEW_RESULT" (seen 1 time)',
        'the detailed result "BRAND_NEW_DETAIL" (seen 1 time)',
    ]
    assert {m for m, _, _ in server.seen} == {"GET"} and {a for *_, a in server.seen} == {"lk"}


def test_a_ucp_business_s_version(started):
    same = started(servers.Business(body={"ucp": {"version": "2026-08-25"}}))
    (r,) = live(ucp=[same.url + "/any/page"])
    assert r.ok and not r.new and r.says == "UCP 2026-08-25"
    newer = started(servers.Business(body={"ucp": {"version": "2026-12-01"}}))
    ((f,),) = [r.new for r in live(ucp=[newer.url])]
    assert f.what == 'the UCP version "2026-12-01"' and f.where == f"{newer.url}/.well-known/ucp"
    for business, why in [
        (servers.Business(status=404, body={}), "answered 404"),
        (servers.Business(body=b"<html>"), "isn't JSON"),
        (servers.Business(body={"ucp": {}}), "names no ucp.version"),
    ]:
        (r,) = live(ucp=[started(business).url])
        assert r.error is not None
        assert why in r.error
    assert live(ucp=["ftp://shop.example"])[0].error == "not an http(s) URL"


@pytest.mark.parametrize("key", ["sk_live_0123", "rk_live_0123", "pk_test_0123", "whatever"])
def test_a_stripe_key_that_isn_t_test_mode_is_refused_before_anything_is_asked(tmp_path, started, key):
    s = started(servers.Stripe())
    (r,) = live(config(tmp_path, at_stripe(tmp_path, s, key)))
    assert r.error is not None
    assert "isn't a test-mode key" in r.error and key not in repr(r) and s.seen == []


def test_lithic_outside_its_sandbox_is_refused_and_nothing_is_asked(tmp_path, started):
    s, lithic = started(servers.Stripe()), started(servers.Lithic())
    card = {
        **at_stripe(tmp_path, s),  # a test key, but not alone
        "lithic": {"api_key": key_file(tmp_path, "l.key", "lk"), "environment": "production", "base_url": lithic.url},
    }
    (r,) = live(config(tmp_path, card))
    assert r.error is not None
    assert 'isn\'t "sandbox"' in r.error and s.seen == [] and lithic.seen == []


@pytest.mark.parametrize(
    "url",
    [
        "https://api.lithic.com",  # production itself
        "https://api.lithic.com/v1",
        "https://lithic-proxy.example",  # anywhere that could pass the key on to production
        "http://sandbox.lithic.com",  # the sandbox, but in the clear
        "https://sandbox.lithic.com.example",
        "https://sandbox.lithic.com@api.lithic.com",
        "https://10.0.0.5:8443",
    ],
)
def test_a_lithic_base_url_that_isn_t_its_sandbox_or_this_machine_is_refused_before_anything_is_asked(tmp_path, url):
    card = {"lithic": {"api_key": key_file(tmp_path, "l.key", "lk"), "environment": "sandbox", "base_url": url}}
    (r,) = live(config(tmp_path, card))
    assert r.source == "config" and "lithic.base_url is neither Lithic's sandbox nor this machine" in (r.error or "")
    assert "lk" not in repr(r)


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1"])
def test_a_lithic_base_url_on_this_machine_is_asked(tmp_path, started, host):
    server = started(servers.Lithic())
    url = server.url.replace("127.0.0.1", host)
    card = {"lithic": {"api_key": key_file(tmp_path, "l.key", "lk"), "environment": "sandbox", "base_url": url}}
    (r,) = live(config(tmp_path, card))
    assert r.source == "lithic" and r.ok and server.seen


def test_an_issuer_s_base_url_must_be_one(tmp_path):
    (r,) = live(config(tmp_path, {"stripe": {"secret_key": key_file(tmp_path, "s.key", KEY), "base_url": "stripe"}}))
    assert r.error is not None
    assert "stripe.base_url: the API's http(s) URL" in r.error


def test_a_config_that_can_t_be_used_is_a_report_that_says_why(tmp_path):
    (empty,) = live(config(tmp_path, {}))
    assert empty.error is not None
    assert empty.source == "config" and "sets up no card issuer" in empty.error
    (missing,) = live(str(tmp_path / "nowhere.json"))
    assert missing.error is not None
    assert "can't read" in missing.error
    (unset,) = live(config(tmp_path, {"lithic": {"api_key": {"env": "NOT_SET_AT_ALL"}, "environment": "sandbox"}}))
    assert unset.error is not None
    assert "NOT_SET_AT_ALL isn't set" in unset.error
    with pytest.raises(ValueError, match="at least 1"):
        live(config(tmp_path, {}), limit=0)


def test_the_command_with_live_checks(tmp_path, started, capsys):
    s = started(
        servers.Stripe({"authorizations": [auth("closed", "spending_controls"), auth("closed", "velocity_check")]})
    )
    shop = started(servers.Business(body={"ucp": {"version": "2026-08-25"}}))
    path = config(tmp_path, at_stripe(tmp_path, s))
    assert main(["mcp", "--live", path, "--ucp", shop.url]) == 0
    out = capsys.readouterr().out
    assert "Live, read-only, with test credentials:" in out
    assert "stripe, test mode: read 2 authorizations, 0 disputes, 0 cards: 1 label(s) Provo doesn't know" in out
    assert '  - the decline reason "velocity_check" (seen 1 time), in authorizations\' request_history.reason' in out
    assert f"ucp {shop.url}: read 1 profile: UCP 2026-08-25: every label one Provo knows" in out
    assert main(["mcp", "--live", path, "--strict"]) == 1  # a label to review fails with --strict
    capsys.readouterr()
    assert main(["mcp", "--live", path, "--json"]) == 0
    reports = json.loads(capsys.readouterr().out)
    assert [r["sdk"] for r in reports["sdks"]] == ["mcp"] and reports["live"][0]["source"] == "stripe"


def test_the_command_refuses_a_live_key_and_fails(tmp_path, capsys):
    path = config(tmp_path, {"stripe": {"secret_key": key_file(tmp_path, "stripe.key", "sk_live_0123")}})
    assert main(["mcp", "--live", path]) == 1
    out = capsys.readouterr().out
    assert "stripe.secret_key isn't a test-mode key" in out and "sk_live_0123" not in out


def test_the_guide_s_test_config_reads_both_issuers(tmp_path, started, monkeypatch):
    """The config the developer guide shows for live checks (Getting started), with its keys where it says they are, and
    each issuer's base_url added (the stand-ins'), as the guide's examples get theirs."""
    docs = Path(__file__).resolve().parents[3] / "docs"
    guide = "\n".join(page.read_text() for page in sorted(docs.rglob("*.md")))
    block = re.search(r"<!-- config:provo.test.json -->\n```json\n(.*?)```", guide, re.S)
    assert block is not None  # the guide shows it
    shown = json.loads(block.group(1))
    s, lithic = started(servers.Stripe()), started(servers.Lithic())
    shown["stripe"]["base_url"], shown["lithic"]["base_url"] = s.url, lithic.url
    (tmp_path / "provo.test.json").write_text(json.dumps(shown))
    key_file(tmp_path, "stripe-test.key", "rk_test_restricted")
    monkeypatch.setenv("LITHIC_SANDBOX_KEY", "lk")
    reports = live(tmp_path / "provo.test.json")
    assert [(r.source, r.ok) for r in reports] == [("stripe", True), ("lithic", True)]
    assert s.seen[0][2] == "Bearer rk_test_restricted" and lithic.seen[0][2] == "lk"
