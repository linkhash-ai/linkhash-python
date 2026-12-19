"""A stand-in policy engine, served over HTTP on this machine, answering as the protocol says an engine does
(specs/linkhash-service-protocol.md): it enrolls an instance against a token it issued, renews its JWT and replaces
its key, checks every request's JWT (its audience too), time, counter and signature over the path as sent, decides
an action by the few rules a test sets, signs its verdict with a key it publishes, and keeps an ask until a person
answers. It checks what it is sent with the core's primitives, never with the client's code.

    engine = EngineStandIn()
    instance = Instance(engine.url, key_file=tmp_path / "instance.json", enrollment_token=engine.token())
    ...
    engine.close()

A domain's tests extend it (the payments library's tests: its policy engine for payments) by its hooks: what an
action's hash is, what an ask is tied to, which capability an action names, what a policy refuses or asks a person
about, what an allow counts, and what more a decision token says.

Its rules, each a switch: refuse (a reason: refuse every action), ask_every (ask a person about every action). Its
failure modes, each a switch: down (503), busy (rate limited: 429), drops (it hangs up without answering), forged (it
signs verdicts with a key it doesn't publish), relabelled (a policy's name written on each answer in place of the one
its token names), slow (seconds it takes over each verdict), overstays (seconds it holds an ask that still waits past
the wait it was asked for), unpublished (it gives no policy's proof: 404, as for a policy never published). prefix: a
path the engine is served under, as behind a proxy that passes it on. What it saw: received (each call), evaluated (each
action put to it), counters (each instance's request numbers), approved (what it counted).
"""

import base64
import hashlib
import json
import os
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from linkhash.core import canonicalize, fingerprint_of, sha256_hex_prefixed

HEADER = {"alg": "EdDSA", "typ": "JWT"}
STATEMENT = {"v", "type", "ledger", "nonce", "createdAt", "body"}
EVALUATE = {"idempotencyKey", "capability", "dryRun", "action"}
RAW = (serialization.Encoding.Raw, serialization.PublicFormat.Raw)
SKEW_SECONDS = 60
AHEAD_SECONDS, OLD_SECONDS = 300, 600  # a statement may be dated this far ahead of the engine's clock, and this old
AUDIENCE = "engine"  # a JWT's audience: who takes it


class Refused(Exception):
    """A request the engine won't act on: its status, why, and its code for a program."""

    def __init__(self, status: int, message: str, code: str | None = None):
        super().__init__(message)
        self.status, self.body = status, {"error": message, **({"code": code} if code else {})}


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def rfc3339(when: datetime) -> str:
    return when.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def signed_by(key_hex: str, signature, message: bytes) -> bool:
    if not isinstance(signature, str) or not signature.startswith("ed25519:"):
        return False
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(key_hex)).verify(bytes.fromhex(signature[8:]), message)
    except (ValueError, InvalidSignature):
        return False
    return True


def claims_of(token: str) -> dict:
    """A compact JWS's claims, unchecked."""
    return json.loads(unb64(token.split(".")[1]))


class EngineStandIn:
    """One organisation, one agent group and its one policy, one agent. capabilities: what the group may use, by id.
    jwt_seconds and certificate_seconds: how long an instance's JWT and its key's certificate last. domain: the
    domain its verdicts are for."""

    domain = "test"

    def __init__(
        self,
        *,
        org="acme",
        group="research",
        agent="briefing-agent",
        capabilities=("research-tool",),
        jwt_seconds=300,
        certificate_seconds=7 * 86400,
        prefix="",
    ):
        self.org, self.group, self.agent = org, group, agent
        self.policy_version = 3
        self.capabilities = list(capabilities)
        self.jwt_seconds, self.certificate_seconds, self.prefix = jwt_seconds, certificate_seconds, prefix
        self._instances_key, self._decisions_key = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
        self._retired: list = []  # decisions keys replaced, oldest first, still published: (key, retiredAt, leakedFrom)
        self._lock = threading.RLock()
        self._tokens: dict[str, int] = {}  # {token hash: uses left}
        self._instances: dict[str, dict] = {}  # {fingerprint: key, certified_until, replaced, revoked}
        self._asks: dict[str, dict] = {}  # {ask id: state, expires_at, bound (what it's tied to), answered (an Event)}
        self._decided: dict[str, str] = {}  # {decision id: the ask it was answered with}
        self._open: dict[str, tuple[str, str]] = {}  # {idempotency key: (its action's hash, its approval's decision)}
        self.refuse: str | None = None
        self.ask_every = False
        self.down = self.busy = self.drops = self.forged = False
        self.slow = 0.0
        self.overstays = 0.0  # seconds an ask that still waits is held past the wait it was asked for
        self.unpublished = False  # it answers 404 for every policy's proof, as for a policy never published
        self.relabelled: str | None = None
        self._asked_under: str | None = None  # the idempotency key of the action being decided
        self.received: list[tuple[str, str]] = []
        self.evaluated: list[dict] = []
        self.counters: dict[str, list[int]] = {}
        self.approved: list[tuple] = []  # (decision id, what it counted...)
        self.server = self._serve()
        self.url = f"http://127.0.0.1:{self.server.server_port}{prefix}"

    # ---- a domain's hooks --------------------------------------------------------------------------------

    def action_hash(self, action: dict) -> str:
        """The action's hash, as its domain binds it."""
        return sha256_hex_prefixed(canonicalize(action))

    def bound(self, action: dict) -> str:
        """What an ask about the action is tied to."""
        return self.action_hash(action)

    def capability_of(self, named, action: dict) -> str:
        """The capability the request names, if the group may use it with this action."""
        if not isinstance(named, str) or named not in self.capabilities:
            raise Refused(
                403, "the request names a capability this agent's group may not use", "instrument_not_allowed"
            )
        return named

    def check_action(self, action: dict) -> None:
        """Refuse an action that isn't one of the domain's (400, bad_request)."""

    def refused_by_policy(self, action: dict) -> str | None:
        """Why the policy refuses the action, before any person's answer counts; None when it doesn't."""
        return self.refuse

    def asks_about(self, action: dict) -> bool:
        """Whether the policy asks a person about the action."""
        return self.ask_every

    def counted(self, action: dict) -> dict | None:
        """What an allow of the action counts against the caps."""
        return None

    def more_claims(self, action: dict, hashed: str, capability: str) -> dict:
        """What more the domain's decision tokens say."""
        return {}

    # ---- what a test does to it ------------------------------------------------------------------------

    @property
    def policy_id(self) -> str:
        """The id of the group's policy: what an instance's JWT carries, and each verdict names."""
        return f"{self.org}/{self.group}"

    def token(self, uses: int = 1, agent: str | None = None, secret: str | None = None) -> str:
        """An enrollment token for the agent, as an operator issues one: good for this many instances. secret: its
        secret part, in place of a random one (it may have dots in it)."""
        token = f"linkhash-enrol.{self.group}.{agent or self.agent}.{secret or os.urandom(16).hex()}"
        with self._lock:
            self._tokens["sha256:" + hashlib.sha256(token.encode()).hexdigest()] = uses
        return token

    def public_key(self) -> Ed25519PublicKey:
        """The key that signs its verdicts."""
        return self._decisions_key.public_key()

    def instances(self) -> list[str]:
        """The fingerprints of the instances it can still take requests from."""
        with self._lock:
            return [fp for fp, i in self._instances.items() if self._usable(i)]

    def revoke(self, fingerprint: str) -> None:
        with self._lock:
            self._instances[fingerprint]["revoked"] = True

    def move_to(self, group: str) -> None:
        """The agent's group now has another policy: a JWT issued before names a stale one."""
        with self._lock:
            self.group = group

    def answer(self, approve: bool = True, ask_id: str | None = None) -> str:
        """A person answers an ask (the only one waiting, unless named): the ask's id."""
        with self._lock:
            waiting = [k for k, a in self._asks.items() if a["state"] == "pending"]
            ask_id = ask_id or waiting[0]
            ask = self._asks[ask_id]
            ask["state"] = "approved" if approve else "denied"
        ask["answered"].set()
        return ask_id

    def answer_once_waited_for(self, approve: bool = True, within: float = 60) -> threading.Thread:
        """A person who answers the ask as soon as its agent is waiting on it (a held call has arrived)."""

        def person():
            until = time.monotonic() + within
            while time.monotonic() < until:
                if any("/v1/agent/asks/" in path and "wait=" in path for _, path in list(self.received)):
                    self.answer(approve)
                    return
                time.sleep(0.02)

        waiting = threading.Thread(target=person, daemon=True)
        waiting.start()
        return waiting

    def replace_decisions_key(self, leaked_from: datetime | None = None) -> None:
        """The engine replaces the key it signs verdicts with: the old one stays published, retired now."""
        with self._lock:
            self._retired.append((self._decisions_key, datetime.now(UTC), leaked_from))
            self._decisions_key = Ed25519PrivateKey.generate()

    def signed(self, claims: dict) -> str:
        """A decision token with these claims, signed with the engine's key now, as the engine would sign it."""
        signing_input = f"{b64(canonicalize(HEADER))}.{b64(canonicalize(claims))}".encode("ascii")
        return f"{signing_input.decode('ascii')}.{b64(self._decisions_key.sign(signing_input))}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    # ---- an instance, for itself ------------------------------------------------------------------------

    def _usable(self, found: dict) -> bool:
        return not found["revoked"] and not found["replaced"] and found["certified_until"] > datetime.now(UTC)

    def _jwt(self, claims: dict) -> str:
        signing_input = f"{b64(canonicalize(HEADER))}.{b64(canonicalize(claims))}".encode("ascii")
        return f"{signing_input.decode('ascii')}.{b64(self._instances_key.sign(signing_input))}"

    def _claims(self, token) -> dict | None:
        try:
            header, claims, signature = token.split(".")
            if json.loads(unb64(header)) != HEADER:
                return None
            self._instances_key.public_key().verify(unb64(signature), f"{header}.{claims}".encode("ascii"))
            found = json.loads(unb64(claims))
        except (AttributeError, ValueError, InvalidSignature):
            return None
        return found if isinstance(found, dict) and time.time() < found.get("exp", 0) else None

    def _identity(self, fingerprint: str) -> dict:
        iat = int(time.time())
        found = self._instances[fingerprint]
        claims = {
            "iss": fingerprint_of(self._instances_key.public_key()),
            "sub": fingerprint,
            "agent": self.agent,
            "group": self.group,
            "org": self.org,
            "policyId": self.policy_id,
            "aud": AUDIENCE,
            "iat": iat,
            "exp": iat + self.jwt_seconds,
            "jti": os.urandom(16).hex(),
        }
        return {
            "jwt": self._jwt(claims),
            "expiresAt": claims["exp"],
            "policyId": self.policy_id,
            "agent": self.agent,
            "group": self.group,
            "instanceFp": fingerprint,
            "certifiedUntil": rfc3339(found["certified_until"]),
        }

    def _statement(self, statement, type_: str, fields: set) -> tuple[dict, str]:
        """(what the statement says, its hash), once it is a statement of this type with exactly these fields, dated
        no further ahead and no older than the engine takes."""
        if not isinstance(statement, dict) or set(statement) != STATEMENT or statement["v"] != "policy-trail/1":
            raise Refused(400, f"a statement has exactly: {', '.join(sorted(STATEMENT))}")
        said = statement["body"]
        if statement["type"] != type_ or not isinstance(said, dict) or set(said) != fields:
            raise Refused(400, f"this takes a {type_} statement with exactly: {', '.join(sorted(fields))}")
        try:
            made = datetime.fromisoformat(str(statement["createdAt"]).replace("Z", "+00:00"))
        except ValueError:
            raise Refused(400, "createdAt is a time") from None
        age = (datetime.now(UTC) - made).total_seconds()
        if age < -AHEAD_SECONDS:
            raise Refused(400, "this statement is dated too far ahead of the engine's clock")
        if age > OLD_SECONDS:
            raise Refused(409, "this statement was made too long ago to act on: make it again")
        return said, sha256_hex_prefixed(canonicalize(statement))

    def _add(self, key_hex: str) -> str:
        fingerprint = fingerprint_of(Ed25519PublicKey.from_public_bytes(bytes.fromhex(key_hex)))
        if fingerprint in self._instances:
            raise Refused(409, "that key is already an instance's: an instance enrolls with a key of its own")
        until = datetime.now(UTC) + timedelta(seconds=self.certificate_seconds)
        self._instances[fingerprint] = {
            "key": key_hex,
            "certified_until": until,
            "replaced": False,
            "revoked": False,
        }
        return fingerprint

    def _enrol(self, body: dict) -> dict:
        statement, token = body.get("statement"), body.get("token")
        said, hashed = self._statement(statement, "instance.enrolled", {"group", "agent", "key", "tokenHash"})
        if not isinstance(token, str) or "sha256:" + hashlib.sha256(token.encode()).hexdigest() != said["tokenHash"]:
            raise Refused(400, "tokenHash isn't the hash of the token presented")
        if not signed_by(said["key"], body.get("signature"), hashed.encode("utf-8")):
            raise Refused(403, "the statement isn't signed with the key it names")
        if self._tokens.get(said["tokenHash"], 0) < 1:
            why = "that enrolment token isn't valid"
            raise Refused(403, why, "not_enrolled")
        named = (said["group"], said["agent"], (statement or {}).get("ledger"))
        if named != (self.group, self.agent, f"group:{self.group}"):
            raise Refused(400, "the statement names another agent group or agent than the token was issued for")
        fingerprint = self._add(said["key"])
        self._tokens[said["tokenHash"]] -= 1
        return self._identity(fingerprint)

    def _challenge(self, body: dict) -> dict:
        if not isinstance(body.get("instanceFp"), str):
            raise Refused(400, "instanceFp is the instance's key fingerprint")
        claims = {"use": "challenge", "sub": body["instanceFp"], "nonce": os.urandom(16).hex()}
        return {"challenge": self._jwt({**claims, "exp": int(time.time()) + 120})}

    def _renew(self, body: dict) -> dict:
        challenge = body.get("challenge")
        claims = self._claims(challenge)
        if not isinstance(challenge, str) or not claims or claims.get("use") != "challenge":
            raise Refused(401, "that challenge isn't one of this engine's, or has expired")
        found = self._instances.get(str(claims.get("sub")))
        if found is None or not self._usable(found):
            why = "this instance isn't enrolled"
            raise Refused(403, why, "not_enrolled")
        if not signed_by(found["key"], body.get("signature"), challenge.encode("ascii")):
            raise Refused(401, "that signature isn't this instance's over the challenge")
        return self._identity(claims["sub"])

    def _rotate(self, body: dict) -> dict:
        statement, signatures = body.get("statement"), body.get("signatures") or {}
        said, hashed = self._statement(statement, "instance.rotated", {"instanceFp", "key"})
        current = self._instances.get(said["instanceFp"])
        if current is None or not self._usable(current):
            why = "this instance isn't enrolled"
            raise Refused(403, why, "not_enrolled")
        if (statement or {}).get("ledger") != f"group:{self.group}":
            raise Refused(400, "the statement's ledger isn't the instance's group's")
        message = hashed.encode("utf-8")
        both = signed_by(current["key"], signatures.get("current"), message)
        if not both or not signed_by(said["key"], signatures.get("next"), message):
            raise Refused(403, "a rotation is signed with the current key and with the new one")
        fingerprint = self._add(said["key"])
        current["replaced"] = True
        return self._identity(fingerprint)

    # ---- an instance's signed request ------------------------------------------------------------------

    def _caller(self, method: str, target: str, data: bytes, headers) -> str:
        """The fingerprint of the instance a request is from, once its JWT, time and signature (over the path as it
        was sent, the engine's prefix and the query too) check."""
        bearer = headers.get("Authorization") or ""
        claims = self._claims(bearer[7:]) if bearer.startswith("Bearer ") else None
        if claims is None or "sub" not in claims or claims.get("use") == "challenge":
            why = "the instance's JWT isn't valid: get a fresh one"
            raise Refused(401, why, "jwt_invalid")
        found = self._instances.get(claims["sub"])
        if found is None or not self._usable(found):
            why = "this instance isn't enrolled"
            raise Refused(403, why, "not_enrolled")
        timestamp, counter = headers.get("X-Linkhash-Timestamp") or "", headers.get("X-Linkhash-Counter")
        if not timestamp.isdigit() or abs(int(timestamp) - time.time()) > SKEW_SECONDS:
            raise Refused(401, "the request's time is missing, or too far from the engine's", "bad_signature")
        if counter is not None and not (counter.isdigit() and len(counter) <= 20):
            raise Refused(401, "the request's counter isn't a whole number", "bad_signature")
        hashed = hashlib.sha256(data).hexdigest()
        if counter is None:
            message = f"linkhash-request\n{method}\n{target}\n{timestamp}\n{hashed}"
        else:
            message = f"linkhash-request/2\n{method}\n{target}\n{timestamp}\n{counter}\n{hashed}"
        if not signed_by(found["key"], headers.get("X-Linkhash-Signature"), message.encode("utf-8")):
            raise Refused(401, "the request isn't signed with the instance's key", "bad_signature")
        if (
            claims.get("policyId") != self.policy_id
            or claims.get("agent") != self.agent
            or claims.get("aud") != AUDIENCE
        ):
            why = "the instance's JWT names another policy than its agent's group has now: get a fresh one"
            raise Refused(409, why, "stale_label")
        if counter is not None:
            self.counters.setdefault(claims["sub"], []).append(int(counter))
        return claims["sub"]

    # ---- deciding an action ------------------------------------------------------------------------------

    def _token(self, fingerprint: str, decision_id: str, kind: str, action: dict, capability: str, counted) -> str:
        iat = int(time.time())
        key = Ed25519PrivateKey.generate() if self.forged else self._decisions_key
        hashed = self.action_hash(action)
        claims = {
            "decisionId": decision_id,
            "kind": kind,
            "policyMode": "enforce",
            "domain": self.domain,
            "actionHash": hashed,
            "capability": capability,
            "agent": self.agent,
            "instanceFp": fingerprint,
            "group": self.group,
            "org": self.org,
            "policyId": self.policy_id,
            "policyVer": self.policy_version,
            "policyHash": "sha256:" + "00" * 32,
            "counted": counted,
            "validUntil": iat + 300 if kind == "allow" else None,
            "idempotencyKey": self._asked_under,
            "iss": fingerprint_of(self._decisions_key.public_key()),
            "iat": iat,
            "exp": iat + 60,
            "jti": os.urandom(16).hex(),
            **self.more_claims(action, hashed, capability),
        }
        signing_input = f"{b64(canonicalize(HEADER))}.{b64(canonicalize(claims))}".encode("ascii")
        return f"{signing_input.decode('ascii')}.{b64(key.sign(signing_input))}"

    def _evaluate(self, fingerprint: str, body) -> dict:
        if not isinstance(body, dict):
            raise Refused(400, "the request is a JSON object", "bad_request")
        if "domain" in body:  # the engine takes the domain from the capability: a caller never picks its policy
            raise Refused(400, "a request names no domain", "bad_request")
        if set(body) - EVALUATE:
            raise Refused(400, f"a request has only: {', '.join(sorted(EVALUATE))}", "bad_request")
        action, key, quote = body.get("action"), body.get("idempotencyKey"), body.get("dryRun", False)
        if not isinstance(action, dict) or not isinstance(quote, bool):
            raise Refused(400, "the action is an object, dryRun a boolean", "bad_request")
        if not isinstance(key, str) or not 1 <= len(key) <= 256:
            raise Refused(400, "idempotencyKey is 1 to 256 characters", "bad_request")
        self.check_action(action)
        hashed = self.action_hash(action)
        capability = self.capability_of(body.get("capability"), action)
        self.evaluated.append(body)
        bound = self.bound(action)
        decision_id, ask, counted = "dec_" + os.urandom(8).hex(), None, None
        answered = next((a for a in self._asks.values() if a["bound"] == bound and a["state"] != "used"), None)
        opened = self._open.get(key)
        refused = self.refused_by_policy(action)
        if opened is not None and opened[0] == hashed:  # asked again while its approval is open: the same one
            kind, reasons, decision_id = "allow", [], opened[1]
        elif opened is not None:  # the key is another action's while that one's approval is open
            kind, reasons = "deny", ["idempotency_key_reused"]
        elif refused is not None:
            kind, reasons = "deny", [refused]
        elif answered is not None and answered["state"] == "denied":
            kind, reasons = "deny", ["approval_refused"]
        elif answered is not None and answered["state"] == "approved":
            kind, reasons = "allow", []
            if not quote:
                answered["state"] = "used"
        elif self.asks_about(action):
            kind, reasons = "ask", ["approval_required"]
            if not quote:
                ask = answered or self._ask(bound)
                self._decided[decision_id] = ask["askId"]
        else:
            kind, reasons = "allow", []
        if kind == "allow":
            counted = self.counted(action)
        if kind == "allow" and not quote and opened is None:
            self._open[key] = (hashed, decision_id)
            self.approved.append((decision_id, *(counted or {}).values()))
        self._asked_under = key
        answer = {
            "kind": kind,
            "reasons": reasons,
            "decisionId": decision_id,
            "policyMode": "enforce",
            "policyId": self.relabelled or self.policy_id,
            "policyVersion": self.policy_version,
            "token": self._token(fingerprint, decision_id, kind, action, capability, counted),
            "validUntil": rfc3339(datetime.now(UTC) + timedelta(seconds=300)) if kind == "allow" else None,
        }
        if ask is not None:
            answer["approval"] = {k: ask[k] for k in ("askId", "approvers", "count", "expiresAt")}
        return answer

    def _ask(self, bound: str) -> dict:
        ask_id = "ask_" + os.urandom(8).hex()
        expires = datetime.now(UTC) + timedelta(hours=24)
        self._asks[ask_id] = {
            "askId": ask_id,
            "approvers": ["finance"],
            "count": 1,
            "expiresAt": rfc3339(expires),
            "state": "pending",
            "bound": bound,
            "answered": threading.Event(),
        }
        return self._asks[ask_id]

    def _told(self, named: str) -> dict:
        ask = self._asks.get(self._decided.get(named, named))
        if ask is None:
            why = "no ask of this agent's goes by that id, nor was any decision of its answered with one"
            raise Refused(404, why, "no_such_ask")
        state = {"pending": "waiting", "approved": "approved", "denied": "refused", "used": "used"}[ask["state"]]
        return {"askId": ask["askId"], "state": state, "expiresAt": ask["expiresAt"]}

    def _proof(self, group: str, version: str) -> dict:
        """The statement that published a policy version, signed by the group's people (here: one key of its own)."""
        if group != self.group or version != str(self.policy_version):
            raise Refused(404, "no such published policy")
        statement = {
            "v": "policy-trail/1",
            "type": "policy.published",
            "ledger": f"group:{group}",
            "nonce": "00" * 8,
            "createdAt": "2026-12-18T10:15:00.000Z",
            "body": {"group": group, "version": self.policy_version, "policyHash": "sha256:" + "00" * 32},
        }
        hashed = sha256_hex_prefixed(canonicalize(statement))
        signer = Ed25519PrivateKey.from_private_bytes(bytes(32))
        return {
            "statement": statement,
            "statementHash": hashed,
            "signatures": [
                {
                    "signature": "ed25519:" + signer.sign(hashed.encode()).hex(),
                    "key": signer.public_key().public_bytes(*RAW).hex(),
                }
            ],
        }

    # ---- every call ----------------------------------------------------------------------------------------

    def _answer(self, method: str, target: str, data: bytes, headers) -> tuple[int, dict]:
        self.received.append((method, target))
        if self.down:
            return 503, {"error": "the engine can't answer now"}
        if self.busy:
            return 429, {"error": "too many requests: ask again shortly", "code": "rate_limited"}
        path = urlsplit(target).path
        if not path.startswith(self.prefix):
            return 404, {"error": "Not Found"}
        path, body = path[len(self.prefix) :], json.loads(data) if data else None
        if self.slow and path == "/v1/evaluate":
            time.sleep(self.slow)
        own = {  # what an instance calls for itself: nothing but its own key vouches for these
            ("POST", "/v1/enrol"): self._enrol,
            ("POST", "/v1/instances/challenge"): self._challenge,
            ("POST", "/v1/instances/token"): self._renew,
            ("POST", "/v1/instances/rotate"): self._rotate,
        }
        try:
            with self._lock:
                if (method, path) == ("GET", "/v1/jwks"):  # to anyone: no credentials
                    return 200, {"keys": self._published()}
                if method == "GET" and path.startswith("/v1/policies/") and path.endswith("/proof"):
                    if self.unpublished:
                        return 404, {"error": "no such published policy"}
                    return 200, self._proof(*path.split("/")[3:5])
                if (method, path) in own:
                    return 200, own[(method, path)](body if isinstance(body, dict) else {})
                caller = self._caller(method, target, data, headers)
                if (method, path) == ("GET", "/v1/instances/me"):
                    return 200, {
                        "instanceFp": caller,
                        "agent": self.agent,
                        "group": self.group,
                        "org": self.org,
                        "policyId": self.policy_id,
                    }
                if (method, path) == ("POST", "/v1/evaluate"):
                    return 200, self._evaluate(caller, body)
                if method != "GET" or not path.startswith("/v1/agent/asks/"):
                    return 404, {"error": "Not Found"}
                told = self._told(path.rsplit("/", 1)[1])
            return 200, self._held(told, target)
        except Refused as refused:
            return refused.status, refused.body

    def _held(self, told: dict, target: str) -> dict:
        """An ask that still waits is held, outside the lock, until a person answers or the time asked for is up."""
        held = min(float(parse_qs(urlsplit(target).query).get("wait", ["0"])[0]), 60)
        if told["state"] != "waiting" or held <= 0:
            return told
        self._asks[told["askId"]]["answered"].wait(held + self.overstays)
        with self._lock:
            return self._told(told["askId"])

    def _published(self) -> list[dict]:
        keys = [
            *(("decisions", k, {"status": "retired", **_times(at, leaked)}) for k, at, leaked in self._retired),
            ("decisions", self._decisions_key, {"status": "active"}),
            ("instances", self._instances_key, {"status": "active"}),
        ]
        return [
            {
                "kty": "OKP",
                "crv": "Ed25519",
                "x": b64(key.public_key().public_bytes(*RAW)),
                "kid": fingerprint_of(key.public_key()),
                "use": use,
                **status,
            }
            for use, key, status in keys
        ]

    def _serve(self) -> ThreadingHTTPServer:
        engine = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _handle(self):
                data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if engine.drops:  # the connection closes with nothing said
                    engine.received.append((self.command, self.path))
                    self.close_connection = True
                    return
                status, answer = engine._answer(self.command, self.path, data, self.headers)
                sent = json.dumps(answer).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(sent)))
                self.end_headers()
                self.wfile.write(sent)

            do_GET = do_POST = _handle

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return server


def _times(retired_at: datetime, leaked_from: datetime | None) -> dict:
    """A retired key's retiredAt, and its leakedFrom if it leaked, as the engine's JWKS writes them."""
    said = {"retiredAt": rfc3339(retired_at)}
    return {**said, "leakedFrom": rfc3339(leaked_from)} if leaked_from else said
