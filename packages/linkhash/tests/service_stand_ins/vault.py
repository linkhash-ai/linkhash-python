"""A stand-in vault, served over HTTP on this machine, answering as the protocol says a vault does
(specs/linkhash-service-protocol.md): its identity (its id and key), an instrument's address, an authorization with
its approved countersignature, a check of what was signed before it is sent, a settled countersignature over a settled
receipt, and reads of what it made.

Every POST is checked as the protocol's request signing says: signed, now, over the path as it was sent (a prefix
too), by the key of the instance the engine's token names; and the first request under a policy version asks for the
policy's proof (policy_proof_needed). It doesn't check the token against the engine's keys.

    vault = VaultStandIn()
    remote = RemoteVault(vault.url, instance=instance)
    ...
    vault.close()

A domain's tests extend it by its hooks: whether the action a request carries is the one its token approves
(approved()), what the vault's key signs for a kind (sign_for()), and whether a signed payment is the one it authorized
(signed_here()). Here a kind "test" is signed with an Ed25519 key over the hash of
the body's payload.

settles: what it answers when asked to countersign: "ok", "mismatch" (422), "not_yet" (409), "unsupported" (422), "down"
(503), "refused" (403, with no code), or one of the codes of a receipt not signed as the approval allows
("receipt_unsigned", "receipt_key_not_approved", "receipt_signature_invalid": 403). checks: "ok", "refused" (403)
or "down" (503).
identity_down: it can't say who it is (GET /v1/identity answers 503). What it saw: authorized, checked, countersign,
read (each request's body), proofs (each policy proof it was given), addressed (each address asked for: its
instrument, kind and network).
"""

import hashlib
import json
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from linkhash.core import canonicalize, sha256_hex_prefixed
from linkhash.core.signing import fingerprint_of

from .engine import claims_of

RECEIPT_CODES = ("receipt_unsigned", "receipt_key_not_approved", "receipt_signature_invalid")
SKEW_SECONDS = 60


class VaultStandIn:
    def __init__(self, vault_id: str = "vault-1", prefix: str = ""):
        self.vault_id, self.prefix, self.settles, self.checks = vault_id, prefix, "ok", "ok"
        self.identity = Ed25519PrivateKey.generate()
        self.wallet_key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
        self.slow = 0.0  # seconds it takes over each check and each countersignature
        self.identity_down = False  # it can't say who it is now (503)
        self.authorized: list[dict] = []
        self.checked: list[dict] = []
        self.countersign: list[dict] = []
        self.read: list[dict] = []
        self.proofs: list[dict] = []
        self.addressed: list[tuple[str, str, str | None]] = []
        self._proven: set = set()  # (group, policy version) whose proof it has seen
        self._made: dict[str, str] = {}  # {decision id: its digest}: one approval, one countersignature
        s = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _answer(self, status: int, body: dict):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                return self._answer(*s._get(self.path))

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                return self._answer(*s._post(self.path, dict(self.headers), raw))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}{prefix}"

    @property
    def public_key(self) -> str:
        return self.identity.public_key().public_bytes_raw().hex()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    # ---- a domain's hooks --------------------------------------------------------------------------------

    def address(self, instrument: str, kind: str, network: str | None) -> dict:
        """The instrument's key, publicly, for one kind: another address for each instrument, kind and network."""
        return {"address": hashlib.sha256(f"{instrument} {kind} {network}".encode()).hexdigest()}

    def approved(self, body: dict, claims: dict) -> bool:
        """Whether the action this body carries is the one the token was signed for. Here a body carries none."""
        return True

    def within(self, body: dict) -> bool:
        """Whether this authorization is a use under an earlier approval, which the vault answers with no
        countersignature: the check of what was signed answers with it."""
        return False

    def sign_for(self, body: dict) -> tuple[dict, str]:
        """(what the rail needs, the hex digest of what was authorized) for an authorization of this body."""
        digest = hashlib.sha256(canonicalize(body.get("payload"))).digest()
        address = self.wallet_key.public_key().public_bytes_raw().hex()
        return {"signature": self.wallet_key.sign(digest).hex(), "address": address}, digest.hex()

    def signed_here(self, body: dict) -> str | None:
        """The hex digest a signed payment is over, if it is signed with the vault's key; else None."""
        digest = hashlib.sha256(canonicalize(body.get("payload"))).digest()
        try:
            self.wallet_key.public_key().verify(bytes.fromhex(str(body.get("signature"))), digest)
        except (ValueError, InvalidSignature):
            return None
        return digest.hex()

    # ---- what it answers -----------------------------------------------------------------------------------

    def _get(self, target: str) -> tuple[int, dict]:
        u = urlsplit(target)
        path = u.path.removeprefix(self.prefix)
        if path == "/v1/identity":
            if self.identity_down:
                return 503, {"error": "down"}
            return 200, {"vaultId": self.vault_id, "key": self.public_key, "next": None}
        if path == "/v1/address":
            query = {k: v[0] for k, v in parse_qs(u.query).items()}
            kind = query.get("kind", "x402-evm")
            self.addressed.append((str(query.get("instrument")), kind, query.get("network")))
            found = self.address(*self.addressed[-1])
            return 200, {"instrument": query.get("instrument"), "kind": kind, **found}
        return 404, {"error": "Not Found"}

    def _post(self, target: str, headers: dict, raw: bytes) -> tuple[int, dict]:
        path = urlsplit(target).path
        route = path.removeprefix(self.prefix)
        body = json.loads(raw)
        handlers = {
            "/v1/authorize": self._authorize,
            "/v1/check": self._check,
            "/v1/countersign": self._countersign,
            "/v1/read": self._read,
        }
        if route not in handlers:
            return 404, {"error": "Not Found"}
        claims = claims_of(body["token"])
        refused = self._from_the_instance(headers, raw, target, claims)
        if refused is not None:
            return refused
        if "policyProof" in body:
            self.proofs.append(body["policyProof"])
            self._proven.add((claims["group"], claims["policyVer"]))
        if route != "/v1/read" and (claims["group"], claims["policyVer"]) not in self._proven:
            return 409, {"error": "send the policy's proof of publication", "code": "policy_proof_needed"}
        if route != "/v1/countersign" and not self.approved(body, claims):  # which carries the receipt instead
            return 403, {"error": "the vault refuses this request: not the action the token approves"}
        if self.slow and route in ("/v1/check", "/v1/countersign"):
            time.sleep(self.slow)
        return handlers[route](body, claims)

    def _from_the_instance(self, headers: dict, raw: bytes, target: str, claims: dict) -> tuple[int, dict] | None:
        """None when the request is signed, now, over the path as sent, by the key the token names; else why not."""
        try:
            key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(headers.get("X-Linkhash-Instance-Key") or ""))
        except ValueError:
            return 401, {"error": "X-Linkhash-Instance-Key is the hex of the instance's public key"}
        if fingerprint_of(key) != claims.get("instanceFp"):
            return 403, {"error": "the request's key isn't the instance the engine approved this payment for"}
        timestamp = headers.get("X-Linkhash-Timestamp") or ""
        if not timestamp.isdigit() or abs(int(timestamp) - time.time()) > SKEW_SECONDS:
            return 401, {"error": "the request's time is missing, or too far from the vault's"}
        signature = headers.get("X-Linkhash-Signature") or ""
        signed = f"linkhash-request\nPOST\n{urlsplit(target).path}\n{timestamp}\n{hashlib.sha256(raw).hexdigest()}"
        try:
            key.verify(bytes.fromhex(signature.removeprefix("ed25519:")), signed.encode())
        except (ValueError, InvalidSignature):
            return 401, {"error": "the request isn't signed with the instance's key"}
        return None

    def _statement(self, claims: dict, type_: str, **more) -> dict:
        """A countersignature as the vault makes one: the verdict it is over, naming the key that signs it."""
        statement = {
            "v": "vault-countersignature/1",
            "type": type_,
            "by": self.vault_id,
            "decisionId": claims["decisionId"],
            "actionHash": claims["actionHash"],
            "domain": claims["domain"],
            "capability": claims["capability"],
            "policyHash": claims.get("policyHash"),
            "issuer": claims.get("iss"),
            **more,
            "at": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "keyFingerprint": fingerprint_of(self.identity.public_key()),
        }
        hashed = sha256_hex_prefixed(canonicalize(statement))
        return {"statement": statement, "signature": "ed25519:" + self.identity.sign(hashed.encode()).hex()}

    def _authorize(self, body: dict, claims: dict) -> tuple[int, dict]:
        self.authorized.append(body)
        answer, digest = self.sign_for(body)
        first = self._made.setdefault(claims["decisionId"], digest)  # one approval, one countersignature
        made = {**answer, "decisionId": claims["decisionId"]}
        if self.within(body):
            return 200, made
        return 200, {**made, "countersignature": self._statement(claims, "vault.approved", authorized=first)}

    def _check(self, body: dict, claims: dict) -> tuple[int, dict]:
        self.checked.append(body)
        if self.checks == "down":
            return 503, {"error": "down"}
        digest = self.signed_here(body)
        if digest is None or self.checks == "refused":
            return 403, {"error": "the vault refuses this request: not the approved instrument's payment"}
        return 200, {
            "countersignature": self._statement(claims, "vault.approved", authorized=digest),
            "decisionId": claims["decisionId"],
        }

    def _countersign(self, body: dict, claims: dict) -> tuple[int, dict]:
        self.countersign.append(body)
        if self.settles in RECEIPT_CODES:
            return 403, {
                "error": "not countersigned: the receipt isn't signed as the approval allows",
                "code": self.settles,
            }
        answers = {
            "mismatch": (
                422,
                {"error": "not countersigned: the rail shows 9999 moved", "code": "countersign_mismatch"},
            ),
            "not_yet": (409, {"error": "not countersigned yet: ask again later", "code": "not_settled_yet"}),
            "unsupported": (
                422,
                {"error": "not countersigned: the rail can't be checked", "code": "countersign_unsupported"},
            ),
            "down": (503, {"error": "down"}),
            "refused": (403, {"error": "the vault refuses this request"}),
        }
        if self.settles in answers:
            return answers[self.settles]
        receipt = body["receipt"]
        paid = receipt.get("amountSettled") or {}
        settled = self._statement(
            claims,
            "vault.settled",
            receiptHash=receipt["receiptHash"],
            settled={"amount": paid.get("amount"), "unit": paid.get("currency")},
            payment={},
        )
        return 200, {"countersignature": settled, "decisionId": claims["decisionId"]}

    def _read(self, body: dict, claims: dict) -> tuple[int, dict]:
        self.read.append(body)
        if claims["decisionId"] not in self._made:
            return 404, {"error": "the vault made nothing for this approval"}
        return 200, {"card": {"id": "card_" + self._made[claims["decisionId"]][:8]}}
