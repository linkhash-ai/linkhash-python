"""The local policy's rules (linkhash.provo.spec.policy.Rules): main's LocalPolicy cases, each limit in one currency,
with no
conversion, plus a budget."""

from decimal import Decimal

import pytest

from linkhash.provo.spec.policy import Rules, merchant_names


def check(rules, amount="0.08", currency="USDC", url="https://api.example.com/x", spent="0", today="0", to=None):
    return rules.check(
        amount={"amount": amount, "currency": currency},
        to=to if to is not None else {"url": url},
        spent=Decimal(spent),
        today=Decimal(today),
    )


def test_the_daily_cap_says_what_s_left():  # the vocabulary's Example 2
    assert check(Rules.of(max_per_day={"USDC": "40.00"}), today="39.95") == ["daily_cap", "remaining:0.05"]
    assert check(Rules.of(max_per_day={"USDC": "40.00"}), today="39.92") == []  # reaching the cap exactly is fine


def test_the_budget_says_what_s_left():
    assert check(Rules.of(budget={"USDC": "20"}), spent="19.95") == ["budget", "remaining:0.05"]
    assert check(Rules.of(budget={"USDC": "20"}), spent="25") == ["budget", "remaining:0"]  # never below nothing


def test_the_merchant_allowlist():
    rules = Rules.of(merchant_allowlist=["api.example.com"])
    assert check(rules) == []  # by the URL's host
    assert check(rules, url="https://evil.example/x") == ["merchant_not_in_allowlist"]
    assert check(Rules.of(merchant_allowlist=["https://api.example.com"])) == []  # by its origin
    assert check(Rules.of(merchant_allowlist=["API.Example.com"])) == []  # case aside
    assert check(Rules.of(merchant_allowlist=["example.com"])) == ["merchant_not_in_allowlist"]  # no subdomains
    assert check(Rules.of(merchant_allowlist=["shop_ok"]), to={"merchantId": "shop_ok", "url": None}) == []
    assert check(Rules.of(merchant_allowlist=[])) == ["merchant_not_in_allowlist"]  # an empty list allows no one


def test_the_allowlist_matches_only_what_the_agent_named():
    # whom the agent asked to pay (intent.to), never the seller's own words (its offer, its payTo, a name it gives)
    assert merchant_names({"url": "https://api.example.com/x?q=1", "name": "Trusted Shop", "payTo": "x"}) == {
        "https://api.example.com/x?q=1",
        "https://api.example.com",
        "api.example.com",
    }


def test_a_currency_no_limit_names_is_refused():
    assert check(Rules.of(max_per_tx={"USD": "1.00"})) == ["currency_mismatch"]
    assert check(Rules.of(merchant_allowlist=["api.example.com"]), currency="DOGE") == []  # no money limits at all


def test_each_currency_is_limited_on_its_own_with_no_conversion():
    rules = Rules.of(max_per_tx={"USD": "50"}, max_per_day={"USDC": "40"}, budget={"USD": "500", "USDC": "20"})
    assert check(rules, amount="60", currency="USD") == ["per_tx_cap"]  # USD's own cap
    assert check(rules, amount="30", currency="USDC") == ["budget", "remaining:20"]  # no per-payment cap in USDC
    assert check(rules, amount="15", currency="USDC", spent="0", today="30") == ["daily_cap", "remaining:10"]
    assert check(rules, amount="15", currency="USDC", spent="5") == []  # 20 in USDC, whatever USD's spent
    assert check(Rules.of(budget={"USD": "500"}), currency="USDC") == ["currency_mismatch"]  # never converted


@pytest.mark.parametrize(
    "rules, error, says",
    [
        # a float: give the amount as a string
        (
            {"max_per_tx": {"USDC": 0.5}},
            TypeError,
            'max_per_tx["USDC"]: give the amount as a string ("20.00"), not a float',
        ),
        ({"budget": {"USDC": True}}, TypeError, 'budget["USDC"]: give the amount as a string ("20.00"), not a bool'),
        ({"budget": {"USDC": "-1"}}, ValueError, 'budget["USDC"]: a limit is a finite amount, 0 or more'),
        ({"budget": {"USDC": "a lot"}}, ValueError, "budget[\"USDC\"]: 'a lot' isn't an amount"),
        (
            {"budget": "20 USDC"},
            ValueError,
            'budget is {currency: amount}, e.g. {"USDC": "20.00"}: one limit per currency',
        ),
        (
            {"max_per_day": {" USDC": "1"}},
            ValueError,
            "max_per_day: each currency is a non-empty string, as the rail reports it (USDC, USD)",
        ),
        (  # not a string at all: the same refusal, not an AttributeError
            {"budget": {5: "1"}},
            ValueError,
            "budget: each currency is a non-empty string, as the rail reports it (USDC, USD)",
        ),
        # a string, not a list of them
        (
            {"merchant_allowlist": "api.example.com"},
            ValueError,
            "merchant_allowlist is a list of hosts, URLs or merchant ids",
        ),
        ({"merchant_allowlist": ["", "x"]}, ValueError, "merchant_allowlist is a list of hosts, URLs or merchant ids"),
    ],
)
def test_rules_it_can_t_read_are_refused_saying_which_and_why(rules, error, says):
    """Catches a refusal that names the wrong rule, or says nothing a developer can act on."""
    import re

    with pytest.raises(error, match=f"^{re.escape(says)}$"):
        Rules.of(**rules)


def test_a_zero_limit_is_a_limit_and_a_zero_amount_an_amount():
    """Catches a limit of 0 refused as unreadable, and a payment of 0 read as unreadable."""
    rules = Rules.of(max_per_tx={"USDC": "0"})
    assert check(rules, amount="0.01") == ["per_tx_cap"] and check(rules, amount="0") == []


def test_every_reason_is_kept_not_only_the_last():
    """Catches a later cap's reasons replacing the earlier ones."""
    rules = Rules.of(
        max_per_tx={"USDC": "0.05"}, max_per_day={"USDC": "0.1"}, budget={"USDC": "0.1"}, merchant_allowlist=["other"]
    )
    assert check(rules, amount="0.08", today="0.05", spent="0.05") == [
        "merchant_not_in_allowlist",
        "per_tx_cap",
        "daily_cap",
        "remaining:0.05",
        "budget",
        "remaining:0.05",
    ]


@pytest.mark.parametrize(
    "amount",
    [
        None,
        "0.08",
        {"currency": "USDC"},
        {"amount": "-1", "currency": "USDC"},
        {"amount": "NaN", "currency": "USDC"},
        {"amount": "Infinity", "currency": "USDC"},
        {"amount": "1", "currency": 840},
    ],
    ids=["none", "not-money", "no-amount", "negative", "nan", "infinite", "currency-not-a-string"],
)
def test_an_amount_it_can_t_read_is_refused_as_unreadable(amount):
    """Catches an unreadable amount that raises, or that passes the caps (a negative one is under every cap)."""
    rules = Rules.of(max_per_tx={"USDC": "1"})
    assert rules.check(amount=amount, to={}, spent=Decimal(0), today=Decimal(0)) == ["unreadable_amount"]


def test_what_s_left_is_written_as_a_plain_decimal():
    """Catches what's left written in exponent form (1E-7)."""
    assert check(Rules.of(budget={"USDC": "0.0000001"}), amount="0.0000002") == ["budget", "remaining:0.0000001"]


def test_the_allowlist_matches_a_wallet_address_and_refuses_a_payee_it_can_t_read():
    """Catches walletAddress left out, and a payee that isn't a dict, or a url that isn't a string, raising."""
    rules = Rules.of(merchant_allowlist=["0xabc"])
    assert check(rules, to={"walletAddress": "0xABC"}) == []
    assert rules.check(amount=None, to=None, spent=Decimal(0), today=Decimal(0)) == ["merchant_not_in_allowlist"]
    assert merchant_names({"url": 5, "merchantId": "m"}) == {"m"}


def test_explain_says_each_reason_in_words_with_its_numbers():
    """Catches a reason explain leaves out, words for the wrong cap, what's left lost or put in place of the
    sentence, and the sentences run together."""
    from linkhash.provo.spec.policy import explain

    rules = Rules.of(max_per_tx={"USDC": "0.05"}, max_per_day={"USDC": "0.1"}, budget={"USD": "1", "USDC": "0.1"})
    money = {"amount": "0.08", "currency": "USDC"}
    reasons = rules.check(amount=money, to={}, spent=Decimal("0.05"), today=Decimal("0.05"))
    assert explain(rules, reasons, money) == (
        "0.08 USDC is over max_per_tx 0.05 USDC; 0.08 USDC would pass max_per_day 0.1 USDC, 0.05 USDC left; "
        "0.08 USDC would pass the budget of 0.1 USDC, 0.05 USDC left"
    )
    doge = {"amount": "1", "currency": "DOGE"}
    assert explain(rules, rules.check(amount=doge, to={}, spent=Decimal(0), today=Decimal(0)), doge) == (
        "the payment is in DOGE, and the policy counts USD, USDC: nothing is converted (give the policy a limit in "
        "DOGE, or pay in one it counts)"
    )
    assert explain(rules, ["unreadable_amount"], None) == ""  # its reason says so


def test_what_the_rules_need():
    assert Rules.of().empty and not Rules.of(merchant_allowlist=["x"]).empty
    assert Rules.of(budget={"USD": "1"}).needs_history and Rules.of(max_per_day={"USD": "1"}).needs_history
    assert not Rules.of(max_per_tx={"USD": "1"}, merchant_allowlist=["x"]).needs_history
    assert Rules.of(max_per_tx={"USD": "1"}, budget={"USDC": "2"}).currencies == {"USD", "USDC"}
