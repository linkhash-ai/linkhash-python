"""UCP's AP2 mandates extension, offline: a business that signs its checkouts (ap2.merchant_authorization, ES256
over the checkout's JCS) and checks both mandates at complete, as it and its payment processor do; the user's
credential provider, which checks the payment mandate before it issues the payment token that carries it (AP2's
flows); the bank's open checkout mandate; and one payment under your policy and the user's mandates, in AP2's order:
ucp.mandates(), the payment mandate to the provider, then complete with its token and the checkout mandate.

The token that carries the mandate (UCP: credential.token, a "composite token") has a format neither UCP nor AP2
defines: the stand-ins' own here, composite()."""

import base64
import json
import time
from typing import TYPE_CHECKING

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from linkhash.core import canonicalize

from linkhash.provo import NO_POLICY, LocalSigner, MandateViolation, PolicyBlocked, payment, policy
from linkhash.provo.mandates.ap2 import mandate
from linkhash.provo.rails import ucp
from support.ap2_bank import AGENT, BANK
from support.ucp_business import BASE, Business, instrument

if TYPE_CHECKING:
    from jwcrypto.jwk import JWK

SIGNER = LocalSigner(bytes(range(32)))
SHOP_KEY = ec.generate_private_key(ec.SECP256R1())
CREDENTIAL_PROVIDER = "https://cp.example"  # the user's credential provider: whom each payment mandate is for (AP2)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def composite(token: str, payment_mandate: str) -> str:
    """The stand-in provider's payment token: its own token, and the payment mandate it checked, carried on to the
    merchant's payment processor."""
    return _b64(json.dumps({"token": token, "payment_mandate": payment_mandate}).encode())


def unwrap(token) -> dict:
    """composite(), read back: {"token", "payment_mandate"}; {} for a token that isn't one."""
    try:
        found = json.loads(base64.urlsafe_b64decode(str(token) + "=" * (-len(str(token)) % 4)))
    except (ValueError, TypeError):
        return {}
    return found if isinstance(found, dict) else {}


class CredentialProvider:
    """A stand-in for the user's AP2 credential provider, as a credential step: given the checkout and the payment
    mandate, it checks the mandate (signed under the bank's key, for this provider) before it issues a payment token,
    which carries it. checked: the closed mandates it accepted."""

    def __init__(self, bank: "JWK | None" = BANK, audience=CREDENTIAL_PROVIDER):
        self.bank, self.audience, self.checked = bank, audience, []

    def __call__(self, checkout: dict, payment_mandate: str) -> dict:
        from ap2.sdk.mandate import MandateClient

        bank = self.bank
        if bank is None:  # no bank set yet: no key to check its mandates with
            raise ValueError("the credential provider has no bank key to check the payment mandate with")
        hops = MandateClient().verify(
            token=payment_mandate, key_or_provider=lambda token: bank, expected_aud=self.audience
        )
        assert isinstance(hops, list)  # a chain verifies to its hops
        self.checked.append(hops[-1])
        return {"type": "PAYMENT_GATEWAY", "token": composite(f"tok_{len(self.checked)}", payment_mandate)}


class SignedBusiness(Business):
    """A UCP business that signs every checkout, as merchant (its id; trip-shop by default), in currency, and at
    complete checks the mandates, as it and its payment processor do (UCP's AP2 extension): the checkout mandate at
    ap2.checkout_mandate, the payment mandate inside the payment token, both signed under bank's key. A complete
    that fails is answered incomplete, and isn't charged. refused: why each one failed. settles_in: the currency its
    completed checkouts are in instead (a business that charges in another currency than it was decided in)."""

    def __init__(
        self,
        total=30000,
        *,
        key=SHOP_KEY,
        merchant="trip-shop",
        currency="USD",
        tamper=False,
        bank=BANK,
        keeps_payment=False,
    ):
        super().__init__(total, keeps_payment=keeps_payment)
        self.key, self.merchant, self.currency, self.tamper, self.bank = key, merchant, currency, tamper, bank
        self.refused: list[str] = []
        self.settles_in: str | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/complete"):
            problem = self._mandates(json.loads(request.content or b"{}"))
            if problem:
                self.refused.append(problem)
                msg = {"type": "error", "code": "mandate_required", "content": problem, "severity": "recoverable"}
                return httpx.Response(200, json=self.checkout("incomplete", messages=[msg]))
        return super().__call__(request)

    def _mandates(self, body: dict) -> str | None:
        return processor_check(body, self.bank)

    def checkout(self, *a, **kw):
        c = super().checkout(*a, **kw)
        c["currency"] = self.settles_in if self.settles_in and c["status"] == "completed" else self.currency
        c["merchant"] = {"id": self.merchant, "name": self.merchant.replace("-", " ").title()}
        header = _b64(json.dumps({"alg": "ES256", "kid": "shop-2026"}).encode())
        signed = {k: v for k, v in c.items() if k != "ap2"}
        signature = self.key.sign(
            f"{header}.{_b64(canonicalize(signed, allow_floats=True))}".encode(), ec.ECDSA(hashes.SHA256())
        )
        r, s = decode_dss_signature(signature)
        c["ap2"] = {"merchant_authorization": f"{header}..{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"}
        if self.tamper:  # the terms changed after signing
            c["totals"] = [{**t, "amount": t["amount"] - 1} for t in c["totals"]]
        return c


def processor_check(body: dict, bank, audience=CREDENTIAL_PROVIDER) -> str | None:
    """What a business and its payment processor check at complete, under UCP's AP2 extension: the checkout mandate
    at ap2.checkout_mandate, and the payment mandate inside the payment token (credential.token), signed under bank's
    key, for the credential provider. Why not, or None."""
    from ap2.sdk.mandate import MandateClient

    if not (body.get("ap2") or {}).get("checkout_mandate"):
        return "no checkout mandate (ap2.checkout_mandate)"
    instruments = (body.get("payment") or {}).get("instruments") or [{}]
    carried = unwrap(((instruments[0] or {}).get("credential") or {}).get("token")).get("payment_mandate")
    if not carried:
        return "the payment token carries no payment mandate"
    if bank is None:
        return "no issuer key to check the payment mandate with"
    try:
        MandateClient().verify(token=carried, key_or_provider=lambda token: bank, expected_aud=audience)
    except Exception as e:
        return f"the payment mandate doesn't verify: {type(e).__name__}"
    return None


def shop_jwk(key=SHOP_KEY) -> dict:
    n = key.public_key().public_numbers()

    def b64(i):
        return _b64(i.to_bytes(32, "big"))

    return {"kty": "EC", "crv": "P-256", "kid": "shop-2026", "x": b64(n.x), "y": b64(n.y)}


def checkout_mandate(*merchant_ids, bank=BANK, holder=AGENT) -> str:
    """The bank's open checkout mandate for the agent (or another holder's key): which shops."""
    from ap2.sdk.generated.open_checkout_mandate import AllowedMerchants, OpenCheckoutMandate
    from ap2.sdk.generated.types.merchant import Merchant
    from ap2.sdk.mandate import MandateClient

    now = int(time.time())
    m = OpenCheckoutMandate(
        constraints=[AllowedMerchants(allowed=[Merchant(id=i, name=i) for i in merchant_ids])],
        cnf={"jwk": json.loads(holder.export_public())},
        iat=now,
        exp=now + 3600,
    )
    return MandateClient().create(payloads=[m], issuer_key=bank)


def shop(business, signer=SIGNER, policy=NO_POLICY):
    """The agent's UCP client for business, with the business's keys (so it completes only signed checkouts).
    policy: what decides every payment made through it (by default none, said outright)."""
    http = httpx.Client(base_url=BASE, transport=httpx.MockTransport(business))
    return ucp.attach(signer, http, policy=policy, business_keys=[shop_jwk(business.key)])


def complete_with(http, checkout, sent, provider=None):
    """complete, in AP2's order: the payment mandate to the credential provider, whose token (carrying it) is the
    instrument's credential, and the checkout mandate where UCP's AP2 extension puts it."""
    pay = {"instruments": [dict(instrument()["instruments"][0])]}
    pay["instruments"][0]["credential"] = (provider or CredentialProvider())(checkout, sent["payment_mandate"])
    body = {"payment": pay, "ap2": {"checkout_mandate": sent["checkout_mandate"]}}
    return http.post(f"/checkout-sessions/{checkout['id']}/complete", json=body)


def buy(
    business,
    open_mandate,
    *,
    checkout=None,
    receipts=(),
    credits=None,
    key="k",
    prev=None,
    bank=BANK,
    limits=None,
    **block,
):
    """One UCP payment under your policy and the user's mandates (a mandate never decides alone). Returns (the
    Payment, what mandates() wrote, or why it was refused in "refused", the checkout, the mandate block).
    checkout: the open checkout mandate (by default for the business's own merchant). limits: your policy (by
    default one that allows up to a million in the business's currency, so the mandate is what refuses)."""
    http = shop(business, policy=limits or policy(policy_id="agent", max_per_tx={business.currency: "1000000"}))
    sent: dict = {}
    allowed = checkout or checkout_mandate(business.merchant, bank=bank)
    business.bank = bank  # the business checks the mandates against the bank that issued them
    with (
        mandate(
            open_mandate, issuer_key=bank, agent_key=AGENT, receipts=receipts, checkout_mandate=allowed, credits=credits
        ) as m,
        payment(agent_name="trip-agent", idempotency_key=key, prev_hash=prev, **block) as p,
    ):
        c = http.post("/checkout-sessions", json={}).json()
        try:
            sent = ucp.mandates(http, c, credential_provider=CREDENTIAL_PROVIDER)
            complete_with(http, c, sent, CredentialProvider(bank))
        except (MandateViolation, PolicyBlocked, ucp.MerchantAuthorizationInvalid, httpx.HTTPError) as e:
            sent["refused"] = str(e)
    return p, sent, c, m
