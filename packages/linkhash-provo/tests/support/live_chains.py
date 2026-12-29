"""Shared live-testnet helpers: the networks, the test wallets, read-only chain
lookups, and a local seller that charges through a facilitator: the public
x402.org one, or, on Base Sepolia, the SDK's own run here with a wallet of
yours (PROVO_BASE_FACILITATOR). Not a test file; the live x402 tests use it."""

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")
pytest.importorskip("solders", reason="install with: uv run --group x402 ...")

# Your testnet wallet file (keys: keep it out of any repo), from new_testnet_wallets.py.
WALLETS_FILE = Path(os.environ.get("PROVO_TESTNET_WALLETS", "")).expanduser()
if os.environ.get("PROVO_LIVE_TESTNET") != "1":
    pytest.skip("set PROVO_LIVE_TESTNET=1 to run live testnet payments", allow_module_level=True)
if not WALLETS_FILE.is_file():
    pytest.skip("set PROVO_TESTNET_WALLETS to your testnet wallet file (docs/testnets.md)", allow_module_level=True)

import requests  # noqa: E402
from eth_utils.crypto import keccak  # noqa: E402  (where it's defined)
from x402.extensions.eip2612_gas_sponsoring.server import (  # noqa: E402
    declare_eip2612_gas_sponsoring_extension,
)
from x402.extensions.eip2612_gas_sponsoring.types import (  # noqa: E402
    EIP2612_GAS_SPONSORING,
    EIP2612_GAS_SPONSORING_KEY,
)
from x402.facilitator import x402FacilitatorSync  # noqa: E402
from x402.http import FacilitatorConfig, HTTPFacilitatorClientSync  # noqa: E402
from x402.http.utils import (  # noqa: E402
    decode_payment_signature_header,
    encode_payment_required_header,
    encode_payment_response_header,
)
from x402.mechanisms.evm.batch_settlement.facilitator import BatchSettlementEvmFacilitator  # noqa: E402
from x402.mechanisms.evm.exact import register_exact_evm_facilitator  # noqa: E402
from x402.mechanisms.evm.signers import FacilitatorWeb3Signer  # noqa: E402
from x402.mechanisms.evm.upto.facilitator import UptoEvmScheme as UptoEvmFacilitatorScheme  # noqa: E402
from x402.schemas import PaymentRequired, PaymentRequirements, ResourceInfo, SupportedResponse  # noqa: E402
from x402.schemas.v1 import PaymentRequiredV1, PaymentRequirementsV1  # noqa: E402

from support.servers import Served  # noqa: E402

# ---- everything needed to reuse these wallets (keys live in WALLETS_FILE) ---

# The public facilitator: x402.org's, or another one that settles these networks (docs/testnets.md)
FACILITATOR_URL = os.environ.get("PROVO_X402_FACILITATOR") or "https://x402.org/facilitator"
FAUCET_URL = "https://faucet.circle.com"
PRICE = "10000"  # 0.01 USDC (6 decimals on both networks)
# Your own facilitator's wallet for Base Sepolia (docs/testnets.md), for when the public one can't settle there. Unset,
# the public one settles.
BASE_FACILITATOR_FILE = os.environ.get("PROVO_BASE_FACILITATOR")
# The public facilitator's own sends that never went out (not the payer's): its wallet's clashing with its own other
# sends, or its node refusing the transaction outright (as on Base Sepolia). The payer's authorization is unused
# then, so the same payload may be settled again.
FACILITATOR_NOT_SENT = (
    "replacement transaction underpriced",
    "nonce too low",
    "nonce provided for the transaction is lower",
    "missing or invalid parameters",
)

NETWORKS = {
    "base-sepolia": {
        "family": "evm",
        "caip2": "eip155:84532",
        "v1_name": "base-sepolia",
        "rpc": "https://sepolia.base.org",
        "chain_id": 84532,
        "usdc": "0x036CbD53842c5426634e7929541eC2318f3dCF7e",
        "extra": {"name": "USDC", "version": "2"},
        # payer and seller: from the wallet file (evm_payer, evm_seller)
        "explorer": "https://sepolia.basescan.org/tx/",
    },
    "solana-devnet": {
        "family": "svm",
        "caip2": "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1",
        "v1_name": "solana-devnet",
        "rpc": "https://api.devnet.solana.com",
        "genesis_prefix": "EtWTRABZaYq6iMfeYKouRu166VU2xqa1",
        "usdc": "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU",
        "extra": {},  # feePayer is added from the facilitator's /supported
        # payer and seller: from the wallet file (sol_payer, sol_seller)
        "explorer": "https://explorer.solana.com/tx/{}?cluster=devnet",
    },
}

# TON is tested in test_x402_ton.py (the public facilitator doesn't settle TON).

WALLETS = json.loads(WALLETS_FILE.read_text())
for _net, _fam in (("base-sepolia", "evm"), ("solana-devnet", "sol")):
    NETWORKS[_net]["payer"] = WALLETS[f"{_fam}_payer"]["address"]
    NETWORKS[_net]["seller"] = WALLETS[f"{_fam}_seller"]["address"]

# ---- read-only chain helpers ------------------------------------------------


def _rpc(url, method, params):
    r = requests.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=30)
    r.raise_for_status()
    body = r.json()
    if "error" in body:
        raise RuntimeError(body["error"])
    return body["result"]


def _evm_call(net, selector_sig, args_hex):
    data = "0x" + keccak(text=selector_sig)[:4].hex() + args_hex
    return _rpc(net["rpc"], "eth_call", [{"to": net["usdc"], "data": data}, "latest"])


def _pad(hexstr):
    return hexstr.lower().removeprefix("0x").rjust(64, "0")


def balance(net, owner):
    """Atomic USDC balance of owner."""
    if net["family"] == "evm":
        return int(_evm_call(net, "balanceOf(address)", _pad(owner)), 16)
    res = _rpc(
        net["rpc"],
        "getTokenAccountsByOwner",
        [owner, {"mint": net["usdc"]}, {"encoding": "jsonParsed", "commitment": "confirmed"}],
    )
    return sum(int(a["account"]["data"]["parsed"]["info"]["tokenAmount"]["amount"]) for a in res["value"])


def evm_authorization_used(net, authorizer, nonce):
    """EIP-3009 authorizationState(authorizer, nonce): has it been used?"""
    out = _evm_call(net, "authorizationState(address,bytes32)", _pad(authorizer) + _pad(nonce))
    return int(out, 16) == 1


def wait_for_tx(net, tx, timeout=90):
    """Poll until the chain reports the transaction. Returns (ok, detail)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if net["family"] == "evm":
            rc = _rpc(net["rpc"], "eth_getTransactionReceipt", [tx])
            if rc:
                return rc["status"] == "0x1", rc
        else:
            t = _rpc(
                net["rpc"],
                "getTransaction",
                [tx, {"encoding": "jsonParsed", "commitment": "confirmed", "maxSupportedTransactionVersion": 0}],
            )
            if t:
                return t["meta"]["err"] is None, t
        time.sleep(3)
    return False, None


def wait_for_balance(net, owner, expected, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        b = balance(net, owner)
        if b == expected:
            return b
        time.sleep(3)
    return balance(net, owner)


# ---- facilitator + local seller ---------------------------------------------


class WithOwnBase:
    """Settles Base Sepolia with the SDK's own facilitator, run here with a wallet of yours, and the rest with the
    public one."""

    def __init__(self, public: HTTPFacilitatorClientSync, wallet_file: Path):
        net = NETWORKS["base-sepolia"]
        self.network, self.public = net["caip2"], public
        wallet = json.loads(wallet_file.read_text())["base_facilitator"]
        assert int(_rpc(net["rpc"], "eth_getBalance", [wallet["address"], "latest"]), 16) > 0, (
            f"your Base Sepolia facilitator {wallet['address']} has no test ETH for gas (docs/testnets.md)"
        )
        signer = FacilitatorWeb3Signer(private_key=wallet["key"], rpc_url=net["rpc"])
        self.own = register_exact_evm_facilitator(x402FacilitatorSync(), signer, networks=self.network)
        self.own.register([self.network], UptoEvmFacilitatorScheme(signer))
        self.own.register([self.network], BatchSettlementEvmFacilitator(signer))
        self.own.register_extension(EIP2612_GAS_SPONSORING)  # Permit2's one-time approval, for a payer with no ETH

    def _for(self, req):
        return self.own if str(req.network) in (self.network, "base-sepolia") else self.public

    def verify(self, payload, requirements):
        return self._for(requirements).verify(payload, requirements)

    def settle(self, payload, requirements):
        return self._for(requirements).settle(payload, requirements)

    def get_supported(self) -> SupportedResponse:
        own, public = self.own.get_supported(), self.public.get_supported()
        others = [k for k in public.kinds if str(k.network) not in (self.network, "base-sepolia")]
        return SupportedResponse(
            kinds=[*own.kinds, *others],
            extensions=sorted({*own.extensions, *public.extensions}),
            signers={**public.signers, **own.signers},
        )


def a_facilitator() -> HTTPFacilitatorClientSync | WithOwnBase:
    """What settles the live x402 payments."""
    public = HTTPFacilitatorClientSync(FacilitatorConfig(url=FACILITATOR_URL))
    return WithOwnBase(public, Path(BASE_FACILITATOR_FILE).expanduser()) if BASE_FACILITATOR_FILE else public


@pytest.fixture(scope="module")
def facilitator():
    return a_facilitator()


@pytest.fixture(scope="module")
def supported(facilitator):
    return facilitator.get_supported()


def _fee_payer(supported, network, version):
    for k in supported.kinds:
        if k.network == network and k.x402_version == version and k.scheme == "exact":
            return (k.extra or {}).get("feePayer")
    return None


class Seller(Served):
    """A local resource server that charges through the real facilitator.
    The seller side isn't under test; the buyer, facilitator and chain are."""

    def __init__(self, facilitator):
        self.facilitator = facilitator
        self.settles = []
        self.drop_reply = False  # settle for real, then answer 502 with no PAYMENT-RESPONSE
        self.facilitator_retries = 0  # settle retried after the facilitator's own nonce clash
        self.generation, self.late = 0, []  # settlements that finished after their test moved on
        seller = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                v1 = seller.version == 1
                sig = self.headers.get("X-PAYMENT" if v1 else "PAYMENT-SIGNATURE")
                if not sig:
                    self.send_response(402)
                    if v1:
                        body = json.dumps(seller.required.model_dump(by_alias=True, exclude_none=True)).encode()
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    self.send_header("PAYMENT-REQUIRED", encode_payment_required_header(seller.required))
                    self.end_headers()
                    return
                payload = decode_payment_signature_header(sig)
                req = seller.required.accepts[0]
                verdict = seller.facilitator.verify(payload, req)
                if not verdict.is_valid:
                    seller.settles.append(("verify_failed", verdict))
                    self.send_response(402)
                    self.end_headers()
                    return
                generation = (
                    seller.generation
                )  # the test that asked; a late settle never lands in the next one's record
                if getattr(seller, "charged", None) is not None:  # upto: the seller settles what it charges
                    req = req.model_copy(update={"amount": str(seller.charged)})
                sr = seller.facilitator.settle(payload, req)
                for wait in (4, 8, 12):
                    said = f"{sr.error_reason or ''} {sr.error_message or ''}".lower()
                    if sr.success or sr.transaction or not any(w in said for w in FACILITATOR_NOT_SENT):
                        break
                    # x402.org's own transaction never went out: its wallet clashed with its own
                    # transactions (back-to-back settlements from many users), or its node refused
                    # it. It names none, and the payer's authorization is unused (settle would say
                    # so otherwise), so a seller may settle the same payload again; this one does, up to
                    # three times.
                    seller.facilitator_retries += 1
                    time.sleep(wait)
                    sr = seller.facilitator.settle(payload, req)
                (seller.settles if generation == seller.generation else seller.late).append(("settled", sr))
                if seller.drop_reply:  # the reply is lost on the way back
                    self.send_response(502)
                    self.end_headers()
                    return
                self.send_response(200 if sr.success else 402)
                self.send_header("X-PAYMENT-RESPONSE" if v1 else "PAYMENT-RESPONSE", encode_payment_response_header(sr))
                self.end_headers()
                self.wfile.write(b'{"data": "ok"}')

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/data"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def charge(self, net, version, fee_payer, permit2=False, upto_facilitator=None, charged=None):
        """upto_facilitator: the facilitator's address, for an upto payment (Permit2 only), which settles
        `charged` (atomic) of the signed PRICE."""
        extra = dict(net["extra"])
        permit2 = permit2 or bool(upto_facilitator)
        self.charged = charged
        if upto_facilitator:
            extra["facilitatorAddress"] = upto_facilitator
        if permit2:
            extra["assetTransferMethod"] = "permit2"
        if fee_payer:
            extra["feePayer"] = fee_payer
        self.version, self.settles = version, []
        self.generation = getattr(self, "generation", 0) + 1
        if version == 1:
            self.required = PaymentRequiredV1(
                x402_version=1,
                accepts=[
                    PaymentRequirementsV1(
                        scheme="exact",
                        network=net["v1_name"],
                        max_amount_required=PRICE,
                        resource=self.url,
                        pay_to=net["seller"],
                        max_timeout_seconds=120,
                        asset=net["usdc"],
                        extra=extra,
                    )
                ],
            )
        else:
            # resource: as the SDK's own HTTP server sends it (the request URL)
            self.required = PaymentRequired(
                resource=ResourceInfo(url=self.url),
                accepts=[
                    PaymentRequirements(
                        scheme="upto" if upto_facilitator else "exact",
                        network=net["caip2"],
                        asset=net["usdc"],
                        amount=PRICE,
                        pay_to=net["seller"],
                        max_timeout_seconds=120,
                        extra=extra,
                    )
                ],
                extensions=(
                    {EIP2612_GAS_SPONSORING_KEY: declare_eip2612_gas_sponsoring_extension()} if permit2 else None
                ),
            )


@pytest.fixture(scope="module")
def seller(facilitator):
    s = Seller(facilitator)
    yield s
    s.close()
