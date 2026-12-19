"""The config's JSON Schema (specs/provo-config.schema.json) and provo.setup() agree: the schema names exactly the
fields setup() reads, a config one refuses the other refuses too, and the configs the docs show follow it. Every
library reads the config against this one schema."""

import json
import re
from typing import TYPE_CHECKING, cast

import pytest

jsonschema = pytest.importorskip("jsonschema")

from support.paths import REPO, SPECS, guide_text  # noqa: E402
from support.sdks import needs  # noqa: E402
from support.values import present  # noqa: E402

from linkhash import provo  # noqa: E402
from linkhash.provo import LocalSigner  # noqa: E402
from linkhash.provo._adapters.config import _fields as _setup  # noqa: E402  (the config's fields)

SCHEMA = json.loads((SPECS / "provo-config.schema.json").read_text())
CHECK = jsonschema.Draft202012Validator(SCHEMA)

if TYPE_CHECKING:
    from linkhash.provo._adapters.setting_up._clients import X402Signer

SIGNER = LocalSigner(bytes(range(32)))


def a_signer() -> "X402Signer":
    """A signer of yours, as setup(x402_signers=) keeps it: these tests never sign with it."""
    return cast("X402Signer", object())


def test_the_schema_is_one_and_names_every_field_setup_reads():
    jsonschema.Draft202012Validator.check_schema(SCHEMA)
    top, defs = SCHEMA["properties"], SCHEMA["$defs"]
    named = {
        "the config": (set(top), _setup._TOP),
        "agent": (set(top["agent"]["properties"]), _setup._AGENT),
        "x402": (set(top["x402"]["properties"]), _setup._X402),
        "x402.networks[]": (set(defs["network"]["properties"]), _setup._NETWORK),
        "x402.networks[].assets[]": (set(defs["asset"]["properties"]), _setup._ASSET),
        "x402.networks[].batch_settlement": (set(defs["batch_settlement"]["properties"]), _setup._BATCH),
        "mpp": (set(top["mpp"]["properties"]), _setup._MPP),
        "mpp.tempo[]": (set(defs["tempo"]["properties"]), _setup._TEMPO),
        "mpp.tempo[].session": (set(defs["tempo"]["properties"]["session"]["properties"]), _setup._SESSION),
        "ucp": (set(top["ucp"]["properties"]), _setup._UCP),
        "acp": (set(top["acp"]["properties"]), _setup._ACP),
        "card": (set(top["card"]["properties"]), _setup._CARD),
        "stripe": (set(top["stripe"]["properties"]), _setup._STRIPE),
        "stripe.shared_payment_tokens": (
            set(top["stripe"]["properties"]["shared_payment_tokens"]["properties"]),
            _setup._SPT,
        ),
        "stripe.issuing": (set(top["stripe"]["properties"]["issuing"]["properties"]), _setup._ISSUING),
        "lithic": (set(top["lithic"]["properties"]), _setup._LITHIC),
    }
    assert {k: v for k, v in named.items() if v[0] != v[1]} == {}
    assert list(SCHEMA["patternProperties"]) == [f"^{_setup.YOURS}"]  # sections of your own, at the top


def a(**rails) -> dict:
    """A config for the agent "a", with rails."""
    return {"agent": {"name": "a"}, **rails}


EVM = {"network": "eip155:84532", "payer_key": "k"}
TEMPO = {"chain_id": 42431, "payer_key": "k", "token_address": "c"}
ENGINE = {"url": "https://policy.example.com"}


@pytest.mark.parametrize(
    "config, says",
    [
        (a(ucp={}, rails=[]), "the config: unknown rails"),
        (a(ucp={}, **{"y-mine": {}}), "the config: unknown y-mine"),
        (a(ucp={"x-mine": 1}), "ucp: unknown x-mine"),  # yours at the top only
        (a(x402={"networks": [{**EVM, "payer_key": {"file": {"path": "k"}}}]}), "x402.networks[0].payer_key"),
        ({"agent": {"name": " "}, "ucp": {}}, "agent.name"),
        (a(preferred_rails=["card"]), "preferred_rails"),
        (
            a(x402={"networks": [{**EVM, "toncenter_api_key": "t"}]}),
            "x402.networks[0].toncenter_api_key: TON networks only",
        ),
        (a(x402={"networks": [{**EVM, "network": "bitcoin:1"}]}), "x402.networks[0].network"),
        (a(x402={"networks": [{**EVM, "network": "eip155:"}]}), "x402.networks[0].network: its CAIP-2 id"),
        (
            a(
                x402={
                    "max_amount_per_payment": "$1",
                    "networks": [
                        {
                            **EVM,
                            "assets": [{"address": "0x1", "symbol": "T", "decimals": 6, "max_amount_per_payment": "0"}],
                        }
                    ],
                }
            ),
            "max_amount_per_payment",
        ),
        (a(mpp={"tempo": [{**TEMPO, "max_amount_per_payment": ".5"}]}), "mpp.tempo[0].max_amount_per_payment"),
        (a(mpp={"tempo": [{**TEMPO, "max_amount_per_payment": " 1"}]}), "mpp.tempo[0].max_amount_per_payment"),
        (
            a(mpp={"tempo": [{**TEMPO, "max_amount_per_payment": 1}]}),
            "mpp.tempo[0].max_amount_per_payment",
        ),  # a number, not a string
        (a(ucp={"platform_profile_url": "agent.example"}), "ucp.platform_profile_url"),
        (a(ucp={"tokenizer": {}}), "ucp: unknown tokenizer"),  # your own step, in code
        (a(ucp={"max_amount_per_payment": {"USD": 100}}), "ucp.max_amount_per_payment.USD"),  # a number
        (a(acp={"max_amount_per_payment": "100"}), "acp.max_amount_per_payment"),
        (a(ucp={"transports": ["rest", "a2a"]}), "ucp.transports"),
        (
            a(x402={"networks": [{"network": "solana:devnet", "payer_key": "k", "batch_settlement": {}}]}),
            "EVM networks only",
        ),
        (a(x402={"networks": [{**EVM, "batch_settlement": {"deposit_multiplier": 2}}]}), "deposit_multiplier"),
        (a(mpp={"tempo": [{**TEMPO, "session": {"top_up_amount": "1"}}]}), "mpp.tempo[0].session.max_deposit"),
        (a(acp={"psp": {"url": "https://psp.example"}}), "acp: unknown psp"),  # your own step, in code
        (
            a(
                ucp={},
                stripe={"secret_key": {"env": "STRIPE_TEST"}, "shared_payment_tokens": {"payment_method_id": "card_1"}},
            ),
            "stripe.shared_payment_tokens.payment_method_id",
        ),
        (a(card={}), "card: the card rail pays through an issuer"),
        (a(lithic={"api_key": {"env": "LITHIC_TEST"}}), "lithic.environment"),
        (
            a(
                stripe={
                    "secret_key": {"env": "STRIPE_TEST"},
                    "issuing": {"can_issue_cards": True, "cardholder_id": "bob"},
                }
            ),
            "stripe.issuing.cardholder_id",
        ),
        (
            a(stripe={"secret_key": {"env": "STRIPE_TEST"}, "issuing": {"can_issue_cards": True}}),
            "stripe.issuing.cardholder_id",
        ),
        (
            a(stripe={"secret_key": {"env": "STRIPE_TEST"}, "issuing": {"cardholder_id": "ich_1"}}),
            "stripe.issuing.cardholder_id",
        ),
        # an API's URL in place of the provider's own: http(s), and toncenter's for TON only
        (
            a(x402={"networks": [{**EVM, "toncenter_url": "https://t.example/api/v3"}]}),
            "toncenter_url: TON networks only",
        ),
        (
            a(
                x402={
                    "networks": [
                        {"network": "tvm:-3", "payer_key": "k", "toncenter_api_key": "t", "toncenter_url": "t"}
                    ]
                }
            ),
            "x402.networks[0].toncenter_url: toncenter's v3 API",
        ),
        (a(stripe={"secret_key": {"env": "STRIPE_TEST"}, "issuing": {}, "base_url": "ftp://x"}), "stripe.base_url"),
        (
            a(lithic={"api_key": {"env": "LITHIC_TEST"}, "environment": "sandbox", "base_url": 5}),
            "lithic.base_url",
        ),
        # the policy engine: its address alone, and nothing else is the library's to check
        (a(ucp={}, policy={}), "policy.url"),
        (a(ucp={}, policy={"url": "policy.example.com"}), "policy.url"),
        (a(ucp={}, policy={"url": "https://agent:secret@policy.example.com"}), "policy.url"),  # no user or password
        (a(ucp={}, policy={"url": "https://policy.example.com/?group=research"}), "policy.url"),
        # a key held by a signer of yours ({"signer": …}): the keys the rails sign with, and toncenter's, only
        (a(stripe={"secret_key": {"signer": "stripe"}, "issuing": {}}), "stripe.secret_key"),
        (a(lithic={"api_key": {"signer": "lithic"}, "environment": "sandbox"}), "lithic.api_key"),
        (a(x402={"networks": [{**EVM, "payer_key": {"signer": ""}}]}), "x402.networks[0].payer_key"),
    ],
)
def test_a_config_the_schema_refuses_setup_refuses_too(config, says, monkeypatch):
    monkeypatch.setenv("LITHIC_TEST", "lithic_key_1")
    monkeypatch.setenv("STRIPE_TEST", "sk_test_1")
    assert not CHECK.is_valid(config), config
    with pytest.raises(ValueError, match=re.escape(says)):
        provo.setup(config, policy=provo.NO_POLICY, signer=SIGNER)


@needs("x402")
def test_a_network_signed_by_a_signer_of_yours_leaves_its_keys_out():
    """No payer_key: the signer is yours, passed in code (x402_signers=). On TON, toncenter's key is then left out too:
    it's for the signer Provo makes from payer_key."""
    for network in ("eip155:84532", "tvm:-3"):
        keyless = a(x402={"networks": [{"network": network}]})
        assert CHECK.is_valid(keyless)
        provo.setup(keyless, policy=provo.NO_POLICY, signer=SIGNER, x402_signers={network: a_signer()})
    ton = a(x402={"networks": [{"network": "tvm:-3", "toncenter_api_key": {"env": "TONCENTER"}}]})
    assert not CHECK.is_valid(ton)
    with pytest.raises(ValueError, match=re.escape("x402.networks[0].toncenter_api_key: for the signer Provo makes")):
        provo.setup(ton, policy=provo.NO_POLICY, signer=SIGNER, x402_signers={"tvm:-3": a_signer()})


@needs("x402", "mpp")
def test_a_key_held_by_a_signer_of_yours_is_named_as_the_schema_says():
    """{"signer": "<ref>"} for each key the rails sign with, and toncenter's: the schema takes it, and so does setup(),
    with the signer that holds them as keys=."""
    config = {
        "agent": {"name": "a", "receipt_signing_key": {"signer": "receipts"}},
        "x402": {
            "networks": [
                {"network": "eip155:84532", "payer_key": {"signer": "base"}},
                {"network": "tvm:-3", "payer_key": {"signer": "ton"}, "toncenter_api_key": {"signer": "toncenter"}},
            ]
        },
        "mpp": {"tempo": [{**TEMPO, "payer_key": {"signer": "tempo"}}]},
    }
    assert CHECK.is_valid(config)
    keys = {name: bytes([i + 1]) * 32 for i, name in enumerate(("receipts", "base", "ton", "tempo"))}
    held = LocalSigner.keys_only(keys=keys, secrets={"toncenter": "toncenter-key"})
    rails = provo.setup(config, policy=provo.NO_POLICY, keyed_signer=held)
    assert {r["rail"]: r["status"] for r in rails.list_rails() if r["rail"] in ("x402", "mpp")} == {
        "x402": "configured",
        "mpp": "configured",
    }
    assert (
        rails.keyed_signer.secret("x402:tvm:-3:toncenter") == "toncenter-key"
    )  # read through the signer that holds it


@needs("x402")
def test_a_section_of_your_own_and_a_key_file_named_by_the_environment_follow_it(tmp_path, monkeypatch):
    (tmp_path / "evm.key").write_text("0x" + "4c" * 32)
    monkeypatch.setenv("EVM_KEY_FILE", str(tmp_path / "evm.key"))
    payer = {"file": {"env": "EVM_KEY_FILE"}}
    config = a(x402={"networks": [{**EVM, "payer_key": payer}]}, **{"x-my-app": {"port": 8402}})
    assert CHECK.is_valid(config)
    assert provo.setup(config, policy=provo.NO_POLICY, signer=SIGNER).list_rails()[0]["status"] == "configured"


@needs("ucp_sdk")  # the config's rail
def test_a_policy_section_is_checked_and_nothing_it_points_to_is_read():
    """Beside its url, the policy section holds what policy(url=...) reads: setup() checks the names, and reads
    nothing they point to, nor asks the engine (the variable isn't set here, and nothing answers at that address). A
    name it doesn't take is refused, by setup() and the schema alike. Catches setup() reading a secret it has no use
    for, or the schema and setup() disagreeing."""
    section = {
        "url": "https://policy.example.com/engine",
        "enrollment_token": {"env": "A_VARIABLE_NOBODY_SET"},
        "instance_key": "keys/instance.json",
        "instrument": {"x402": {"address": "0x" + "aa" * 20, "network": "eip155:84532"}, "card": "corp-card"},
    }
    config = a(ucp={}, policy=section)
    assert CHECK.is_valid(config)
    assert provo.setup(config, policy=provo.NO_POLICY, signer=SIGNER).list_rails()  # made: the section stopped nothing
    wrong = a(ucp={}, policy={**section, "a_setting": 1})
    assert not CHECK.is_valid(wrong)
    with pytest.raises(ValueError, match="a_setting"):
        provo.setup(wrong, policy=provo.NO_POLICY, signer=SIGNER)


CONFIG = re.compile(r"<!-- config:([\w.-]+) -->\n```json\n(.*?)```", re.S)


def test_the_configs_the_docs_show_follow_the_schema():
    """Every config a guide page shows (each marked <!-- config:NAME -->, a rail's page's too), and the quickstart's,
    follows the schema. Catches a config on a page that setup() would refuse, or a schema change the docs missed."""
    found = CONFIG.findall(guide_text())
    shown = dict(found)
    assert len(shown) == len(found), "each config's name appears once across the guide's pages"
    assert {"provo.json", "every-rail", "provo.test.json"} <= set(shown)  # the ones other tests read
    shown["the quickstart's"] = (REPO / "examples" / "quickstart" / "provo.json").read_text()
    for name, text in shown.items():
        errors = sorted(f"{list(e.absolute_path)}: {e.message}" for e in CHECK.iter_errors(json.loads(text)))
        assert errors == [], name


def test_the_default_cap_is_one_number_in_the_code_the_schema_and_the_guide():
    """Provo's default cap per payment on the checkout and card rails (_caps.DEFAULT, what a rail gets when its config
    sets none) is the schema's rail_cap default, what the guide says it is, and what the guide's config writes for each
    rail's "default", so users see it. Catches one of them changed without the others."""
    from decimal import Decimal

    from linkhash.provo._adapters import _caps
    from linkhash.provo.spec.policy import plain

    rail_cap = SCHEMA["$defs"]["rail_cap"]["oneOf"][1]["properties"]["default"]["default"]
    text = guide_text()
    config = json.loads(present(re.search(r"<!-- config:every-rail -->\n```json\n(.*?)```", text, re.S)).group(1))
    written = {Decimal(config[rail]["max_amount_per_payment"]["default"]) for rail in ("ucp", "acp", "card")}
    assert Decimal(rail_cap) == _caps.DEFAULT and written == {_caps.DEFAULT}
    assert f"**Provo's default is {plain(_caps.DEFAULT)},**" in text
