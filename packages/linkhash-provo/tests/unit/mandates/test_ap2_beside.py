"""Where a receipt's AP2 mandate goes (spec/personal.py, kind "mandate"): inside the receipt by default
(PlainPersonal), with a warning once per process, or beside it (SaltedPersonal), intent.mandate null and
intent.mandateRef the same. And checking a receipt against its mandate either way: carried, given beside
(check_chain(…, mandates=…), provo verify --mandates), or neither, when the checks say they weren't run.
Offline: real mandates signed with the official AP2 SDK, the stand-in bank and signed business."""

import json
import subprocess
import sys

import pytest

pytest.importorskip("ap2", reason="install with: uv run --group ap2 ...")

from jwcrypto.jwk import JWK, JWKSet
from support.ap2_bank import BANK, budget, issue, payees
from support.ucp_ap2 import SIGNER, SignedBusiness, buy
from support.values import present

from linkhash.provo import PlainPersonal, SaltedPersonal, verify
from linkhash.provo.mandates.ap2 import MandateChecks, check_chain
from linkhash.provo.spec.personal_plain import MANDATE_WARNING


def bank():
    return JWK.from_json(BANK.export_public())


def bought(personal, token, totals, *, separately=False):
    """Checkouts under token, one after another and linked, each in a payment(personal=…) block: the receipts, the
    presentations each kept beside its receipt ({receiptId: presentation}), and the mandate."""
    chain, beside, m = [], {}, None
    for n, total in enumerate(totals):
        prev = chain[-1]["receiptHash"] if chain else None
        receipts = [] if separately else chain
        p, _, _, m = buy(SignedBusiness(total), token, receipts=receipts, key=f"k{n}", prev=prev, personal=personal)
        receipt = present(p.receipt)
        chain.append(receipt.to_dict())
        kept = receipt.beside or {}
        if kept.get("mandate"):
            beside[receipt.receipt_id] = kept["mandate"]
    return chain, beside, present(m)


def ref_of(m, presentation: str) -> str:
    """The mandateRef a presentation names: the open mandate's hash, then the closed one's (as AP2 hashes them)."""
    from ap2.sdk.mandate import MandateClient
    from ap2.sdk.utils import compute_sha256_b64url

    return f"ap2:{m.id}:{compute_sha256_b64url(MandateClient().get_closed_mandate_jwt(presentation))}"


# ---- where the mandate goes -----------------------------------------------------------------------------------------


def test_by_default_the_mandate_is_inside_the_receipt():
    """PlainPersonal keeps today's receipt: the presentation in intent.mandate, nothing beside, mandateRef its
    hashes. Catches the mandate moved by default."""
    chain, beside, m = bought(PlainPersonal(), issue(budget(3000)), [1000, 2000])
    assert beside == {} and all(r["intent"]["mandate"] for r in chain)
    assert [r["intent"]["mandateRef"] for r in chain] == [ref_of(m, r["intent"]["mandate"]) for r in chain]


def test_the_default_warns_once_per_process_when_it_writes_a_mandate():
    """In a process of its own: two mandates written inside, one warning, pointing at keeping it beside; a purpose
    alone, none. Catches no warning, one for each payment, or one for a payment with no mandate."""
    script = (
        "import logging; from linkhash.provo import PlainPersonal; logging.basicConfig(format='%(message)s'); "
        "p = PlainPersonal(); p.kept('purpose', 'a brief', None, idempotency_key='k1'); print('-', flush=True); "
        "p.kept('mandate', 'one~~two', None, idempotency_key='k2'); "
        "PlainPersonal().kept('mandate', 'three~~four', None, idempotency_key='k3')"
    )
    ran = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)
    assert ran.stdout == "-\n" and ran.stderr.splitlines() == [MANDATE_WARNING]
    assert "SaltedPersonal" in MANDATE_WARNING and "for good" in MANDATE_WARNING


def test_salted_keeps_the_mandate_beside_with_the_same_mandate_ref():
    """SaltedPersonal: intent.mandate null inside the hash, the presentation on receipt.beside["mandate"], and
    mandateRef computed from it as when it is inside. Catches the presentation left in, lost, or a mandateRef that
    depends on where the mandate went."""
    chain, beside, m = bought(SaltedPersonal(), issue(budget(3000)), [1000])
    [r] = chain
    assert r["intent"]["mandate"] is None and "mandate" in r["intent"]  # the key is there, null
    assert r["intent"]["mandateRef"] == ref_of(m, beside[r["receiptId"]])
    assert beside[r["receiptId"]] not in json.dumps(r)
    assert verify(chain, [SIGNER.public_key()]).ok


# ---- checking it ----------------------------------------------------------------------------------------------------


def test_a_mandate_given_beside_is_checked_as_one_inside():
    """Two payments that each fit, together over the budget: with the presentations given beside, the check finds
    it as it does when they are inside. Catches beside mandates ignored, or a check that runs only inside."""
    token = issue(budget(500), payees("trip-shop"))
    inside, _, _ = bought(PlainPersonal(), token, [30000, 30000], separately=True)
    chain, beside, m = bought(SaltedPersonal(), token, [30000, 30000], separately=True)
    for receipts, given in ((inside, None), (chain, beside)):
        [report] = check_chain(receipts, issuer_keys=bank(), credits={}, mandates=given)
        assert not report.ok and [rid for rid, _ in report.violations] == [receipts[1]["receiptId"]]
        assert "exceeds budget" in report.violations[0][1] and report.unchecked == []
        assert "AllowedPayees" in report.checked and report.spent == {"amount": "600", "currency": "USD"}
    v = verify(chain, [SIGNER.public_key()], checks=[MandateChecks(issuer_keys=bank(), credits={}, mandates=beside)])
    assert not v.ok and v.broken_at == chain[1]["receiptId"]


def test_a_wrong_mandate_given_beside_fails_naming_its_receipt():
    """A presentation given beside a receipt it wasn't made for (another payment's): its closed mandate isn't the
    one the receipt's mandateRef names. Catches a beside mandate believed without checking it against the receipt."""
    chain, beside, _ = bought(SaltedPersonal(), issue(budget(3000)), [1000, 2000])
    first, second = (r["receiptId"] for r in chain)
    swapped = {first: beside[second], second: beside[first]}
    [report] = check_chain(chain, issuer_keys=bank(), mandates=swapped)
    assert not report.ok and {rid for rid, _ in report.violations} == {first, second}
    assert all("closed mandate" in why for _, why in report.violations)
    with pytest.raises(ValueError, match="no receipt rcpt_nowhere"):
        check_chain(chain, issuer_keys=bank(), mandates={"rcpt_nowhere": beside[first]})


def test_a_mandate_given_beside_that_isn_t_the_one_inside_is_caught():
    """The receipt carries its own presentation and another payment's is given beside it: they can't both be its
    own. Catches the one given silently ignored."""
    chain, _, _ = bought(PlainPersonal(), issue(budget(3000)), [1000, 2000])
    first, second = chain
    rid, own, other = first["receiptId"], first["intent"]["mandate"], second["intent"]["mandate"]
    [report] = check_chain(chain, issuer_keys=bank(), mandates={rid: own})
    assert report.ok, report.violations
    [report] = check_chain(chain, issuer_keys=bank(), mandates={rid: other})
    assert not report.ok
    assert report.violations == [(rid, "ap2: the mandate given beside it isn't the one it carries")]


def test_a_mandate_neither_inside_nor_given_is_not_checked_and_still_verifies():
    """Kept beside and not given: no finding, and the report says its checks weren't run. Catches a receipt failed for
    keeping its mandate beside, or a pass that hides that nothing was checked."""
    chain, beside, _ = bought(SaltedPersonal(), issue(budget(500)), [30000, 30000], separately=True)
    [report] = check_chain(chain, issuer_keys=bank(), credits={})
    assert report.ok and report.unchecked == [r["receiptId"] for r in chain] and report.checked == []
    v = verify(chain, [SIGNER.public_key()], checks=[MandateChecks(issuer_keys=bank(), credits={})])
    assert v.ok, v.error
    first = chain[0]["receiptId"]  # one given: the mandate's limits run over both, the other's own checks don't
    [report] = check_chain(chain, issuer_keys=bank(), credits={}, mandates={first: beside[first]})
    assert not report.ok and report.unchecked == [chain[1]["receiptId"]]


def test_provo_verify_takes_the_mandates_kept_beside(tmp_path, capsys):
    """provo verify --mandates: one JSON object per line, {receiptId, mandate}. Without it, the output says the
    receipts' mandates weren't checked."""
    from cryptography.hazmat.primitives import serialization

    from linkhash.provo.cli import main

    chain, beside, _ = bought(SaltedPersonal(), issue(budget(3000), payees("trip-shop")), [1000])
    pub = SIGNER.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    (tmp_path / "agent.pub").write_bytes(pub)
    banks = JWKSet()
    banks.add(bank())
    (tmp_path / "banks.jwks").write_text(banks.export(private_keys=False))
    (tmp_path / "receipts.jsonl").write_text("".join(json.dumps(r) + "\n" for r in chain))
    lines = [json.dumps({"receiptId": rid, "mandate": m}) for rid, m in beside.items()]
    (tmp_path / "mandates.jsonl").write_text("\n".join(lines) + "\n")
    argv = ["verify", str(tmp_path / "receipts.jsonl"), "--receipt-signer-key", str(tmp_path / "agent.pub")]
    argv += ["--mandate-issuer-keys", str(tmp_path / "banks.jwks")]

    assert main(argv) == 0
    out = capsys.readouterr().out
    assert "1 receipts were made under it with the mandate beside them: not checked (add --mandates)" in out
    assert "within it" not in out
    assert main([*argv, "--mandates", str(tmp_path / "mandates.jsonl")]) == 0
    out = capsys.readouterr().out
    assert "issued by bank" in out and "AllowedPayees" in out and "within it" in out and "not checked" not in out
    (tmp_path / "bad.jsonl").write_text('{"receiptId": "x"}\n')
    assert main([*argv, "--mandates", str(tmp_path / "bad.jsonl")]) == 2
    assert "line 1" in capsys.readouterr().err
