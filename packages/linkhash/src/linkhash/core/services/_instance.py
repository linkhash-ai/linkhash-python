"""An agent's instance, as a policy engine knows it: a key it made and holds, an enrollment, a short-lived JWT, and a
signature on every request.

    instance = Instance("https://policy.example.com", key_file="keys/instance.json", enrollment_token=TOKEN)
    status, answer = instance.request("GET", "/v1/instances/me")

Its key is in a file (key_file=...), or in a store of yours (keys=...): a KMS that signs with it, say.

It enrolls on first use, renews its JWT when it runs out or is turned away as stale, and replaces its key before its
certificate lapses: once fewer than 24 hours of it are left, or half of it for a certificate shorter than two days that
it was given whole (one it only renewed with, after a restart, is replaced at 24 hours). The
token is needed once: an enrolled instance renews with its key alone.

A replacement whose answer never arrived (the engine may have made it) is finished at once, without a restart: the
instance renews with its current key, and if the engine no longer knows that one, with the key it was moving to.

One instance may be used from many threads at once: it enrolls, renews and replaces its key one caller at a time, and
the others wait for it. Its requests are numbered from one count for its key's store (its file, or its store's name),
shared by the whole process, so two Instance objects on one key file still look like one holder of the key to the
engine. Each request's number is higher than the last; processes sharing a key must share one count.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import urllib.parse
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from linkhash.core import fingerprint_of
from linkhash.core.errors import EngineUnavailable, IntegrationError, PolicyServiceError

from ._address import service_address, shown
from ._instance_keys import InstanceKey, InstanceKeys
from ._key_file import KeyFile, public_hex
from ._on_threads import on_thread
from ._signed_by import signed_by as _signed_by
from ._statements import sign, sign_text, statement
from ._transport import Send, http_sender

log = logging.getLogger("linkhash.core")

RENEW_EARLY_SECONDS = 30  # a JWT this close to expiring is renewed first
# what a request to the engine and its answer carry, named when they would cross a network unencrypted
ENGINE_CARRIES = "the instance's enrollment token and JWT, its requests and the engine's answers"
ROTATE_EARLY_SECONDS = 24 * 3600  # a certificate this close to lapsing is replaced first (or half of a short one)
RENEW_ON = ("jwt_invalid", "stale_label")  # the engine's codes that a fresh JWT answers
NOT_ENROLLED = "not_enrolled"  # the engine's code for a key it doesn't certify: renewed when another holder replaced it
UNAVAILABLE = ("rate_limited",)  # the engine's codes for "ask again", not "fix something"
PATIENT_SECONDS = 75.0  # how long a call the engine may hold (for a minute at most) is waited on
PROOF_TRIES = 3  # a vault request signed again at most this often, while its store's key is being replaced

# The number of the last request this process signed with each key's store: each is higher than any before it. A
# store's count starts at the time it is first used here, in microseconds, so a restart never goes back over numbers
# already used, and a copy of the key (another file, another process) counts far from this one.
_counting = threading.Lock()
_counted: dict[str, int] = {}


def _next_number(store: str) -> int:
    with _counting:
        number = _counted.get(store, time.time_ns() // 1000) + 1
        _counted[store] = number
        return number


def _enrollment_names(token: str) -> tuple[str, str]:
    """Return (group, agent) an enrollment token names: linkhash-enrol.<group>.<agent>.<secret>. The secret is the
    engine's, read as it is, dots and all."""
    parts = token.split(".", 3)
    if len(parts) != 4 or parts[0] != "linkhash-enrol" or not all(parts[1:]):
        raise IntegrationError("that isn't an enrollment token")
    return parts[1], parts[2]


class Instance:
    """An agent's instance at a policy engine: its key, its enrollment, and its signed requests.

    Args:
        url: The engine's address: http(s), with no user, password, query or fragment.
        key_file: Where this instance keeps its key. One file, one instance.
        keys: In place of `key_file`, a store of yours that holds its keys (a KMS's, say): the instance never holds
            them. It has `name`, `key()`, `next_key()`, `has_next()` and `promote()`.
        enrollment_token: The token an operator issued for this agent, or a function that returns it, called only
            when the instance has to enroll. Once it is enrolled the token is never read again.
        timeout: Seconds each request is waited on, from sending it to the last byte of its answer.
        send: A transport of your own in place of HTTP: `(method, path, body bytes or None, headers) -> (status,
            parsed JSON)`.
        clock: The time in seconds, in place of the machine's.

    Raises:
        TypeError: Neither `key_file` nor `keys` is given, or both are.
        ValueError: The address isn't an http(s) URL, or carries a user, password, query or fragment.
    """

    def __init__(
        self,
        url: str,
        *,
        key_file: str | os.PathLike | None = None,
        keys: InstanceKeys | None = None,
        enrollment_token: str | Callable[[], str] | None = None,
        timeout: float = 5.0,
        send: Send | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if keys is None and key_file is not None:
            keys = KeyFile(key_file)
        elif keys is None or key_file is not None:
            raise TypeError(
                "an instance keeps its key in a file (key_file=...), or in a store of yours (keys=...): give one"
            )
        self.url = service_address(url, "the policy engine's address", carries=ENGINE_CARRIES)
        # a path in the address goes in front of every request's path, and is signed with it: the engine checks the
        # signature over the path it was sent
        self._under = urllib.parse.urlsplit(self.url).path.rstrip("/")
        self.keys: InstanceKeys = keys
        self._counted_as = self.keys.name  # what its requests are numbered under
        self.enrollment_token, self.clock = enrollment_token, clock
        self._timeout, self._own_send = timeout, send
        self._send = send or http_sender(self.url, timeout)
        # the engine's last answer: jwt, expiresAt, policyId, agent, group, instanceFp, certifiedUntil
        self._identity: dict | None = None
        # (certifiedUntil, how long that certificate lasts as first seen here): what says when it is replaced
        self._certificate: tuple[str, float] | None = None
        self._keeping = threading.RLock()  # held to enroll, renew or replace the key: one caller does it

    def __repr__(self) -> str:
        return f"Instance({shown(self.url)!r})"

    # ---- who this instance is --------------------------------------------------------------

    @property
    def fingerprint(self) -> str:
        """The instance's key's fingerprint, as the engine names it."""
        return fingerprint_of(self.keys.key().public_key())

    @property
    def identity(self) -> dict:
        """Its agent, group and policy, as the engine last said: enrolling or renewing first if need be."""
        return self._ensure()

    @property
    def last_identity(self) -> dict | None:
        """What the engine last said of this instance, without asking it: None before it has been asked."""
        return self._identity

    @property
    def public_key(self) -> str:
        """The instance's public key, 32 bytes in hex."""
        return public_hex(self.keys.key())

    # ---- calling the engine ----------------------------------------------------------------

    def request(
        self, method: str, path: str, body: dict | None = None, patient: bool | float = False
    ) -> tuple[int, dict | None]:
        """Send the engine a signed request, and return its answer.

        Turned away for a JWT that ran out or names a policy the agent no longer has, it renews once and asks again.
        Turned away for a key the engine doesn't know while a replacement of it is under way, it finishes the
        replacement (the engine took the new key, and its answer was lost) and asks again.

        Args:
            method: The HTTP method.
            path: The path, with its query when it has one: both are signed, behind the path in the engine's address
                (if it has one), as they are sent.
            body: The JSON body, or None.
            patient: The engine may hold this call for a while before it answers (a wait for a person's answer), so
                it is waited on for longer: for that many seconds more than the instance's timeout, or for True,
                `PATIENT_SECONDS`.

        Returns:
            `(status, the answer's JSON)`.

        Raises:
            EngineUnavailable: The engine can't answer now: ask again.
            IntegrationError: The engine turned the request away for the integration (its `code` says why).
        """
        identity = self._ensure()
        status, answer = self._signed(identity, method, path, body, patient)
        if self._replaced_unheard(answer):
            status, answer = self._signed(self._recovered(identity), method, path, body, patient)
        elif self._stale(identity, answer):
            status, answer = self._signed(self._renewed(identity), method, path, body, patient)
        return answered(method, path, status, answer)

    async def arequest(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict | None]:
        """Send the engine a signed request as `request()` does, on a thread, without holding the event loop.

        Args:
            method: The HTTP method.
            path: The path, with its query.
            body: The JSON body, or None.
        """
        return await on_thread(self.request, method, path, body)

    def read(self, path: str) -> tuple[int, Any]:
        """Return `(status, answer)` of a GET the engine answers anyone, sent unsigned: its published keys, a policy's
        publication proof.

        Args:
            path: The path.
        """
        return self._send("GET", path, None, {})

    def signature_headers(self, method: str, path: str, data: bytes, counted: bool = False) -> dict:
        """Return the headers that sign one request with this instance's key.

        That is its time, and its signature over the method, path, time and body's hash; numbered too, when
        `counted`. The engine takes these with the instance's JWT. A vault takes them with the public key
        (`proof_headers()`).

        Args:
            method: The HTTP method.
            path: The path, with its query.
            data: The body's bytes (empty for none).
            counted: Number the request, and sign the number with it. Each request's number is higher than the last;
                processes sharing a key must share one count.
        """
        return self._signed_with(self.keys.key(), method, path, data, counted)

    def _signed_with(self, key: InstanceKey, method: str, path: str, data: bytes, counted: bool = False) -> dict:
        """The headers of `signature_headers()`, signed with this key."""
        unsigned, message = self._to_sign(method, path, data, self._number() if counted else None)
        return {**unsigned, "X-Linkhash-Signature": sign_text(key, message)}

    def proof_headers(self, method: str, path: str, data: bytes) -> dict:
        """Return what proves a request is this instance's to a service that knows it by its key (a vault).

        That is the public key, and the signature of `signature_headers()`. Where the store gives a key by its name
        (one in a key service), the signature is checked against the key named before it is sent, and made again if
        the key was replaced between the two: a vault would refuse a request named by one key and signed by another.

        Args:
            method: The HTTP method.
            path: The path, with its query.
            data: The body's bytes.

        Raises:
            EngineUnavailable: The store's key was replaced under every try.
        """
        for _ in range(PROOF_TRIES):
            key = self.keys.key()  # read once: one key named and signing, where the store gives the key itself
            unsigned, message = self._to_sign(method, path, data, None)
            named, signature = public_hex(key), key.sign(message.encode("utf-8"))
            if isinstance(key, Ed25519PrivateKey) or _signed_by(named, signature, message):
                return {
                    "X-Linkhash-Instance-Key": named,
                    **unsigned,
                    "X-Linkhash-Signature": "ed25519:" + signature.hex(),
                }
            # a store that gives a key by its name (a key service's) had it replaced between naming it and signing
        raise EngineUnavailable("the instance's key was replaced while each request was signed: ask again")

    def _stale(self, identity: dict, answer: object) -> bool:
        """Whether the engine turned the request away for a JWT a renewal answers."""
        code = answer.get("code") if isinstance(answer, dict) else None
        return code in RENEW_ON or (code == NOT_ENROLLED and self._moved(identity))

    def _replaced_unheard(self, answer: object) -> bool:
        """Whether the engine turned the request away for a key it doesn't know while a replacement of it is under
        way: the engine may have taken the new key, and its answer was lost."""
        code = answer.get("code") if isinstance(answer, dict) else None
        return code == NOT_ENROLLED and self.keys.has_next()

    def _recovered(self, stale: dict) -> dict:
        """Under the store's hold: the instance as the engine knows it now, found as a start finds it (its key, else
        the key a replacement was moving to). By whichever caller gets here first."""
        with self._keeping, self._held():
            if self._identity is not None and self._identity is not stale:
                return self._identity
            return self._start()

    def _to_sign(self, method: str, path: str, data: bytes, number: int | None) -> tuple[dict, str]:
        """(the request's headers but the signature, what is signed): numbered, when a number is given."""
        timestamp, hashed = str(int(self.clock())), hashlib.sha256(data).hexdigest()
        if number is None:
            message = f"linkhash-request\n{method.upper()}\n{path}\n{timestamp}\n{hashed}"
            return {"X-Linkhash-Timestamp": timestamp}, message
        message = f"linkhash-request/2\n{method.upper()}\n{path}\n{timestamp}\n{number}\n{hashed}"
        return {"X-Linkhash-Timestamp": timestamp, "X-Linkhash-Counter": str(number)}, message

    def _signed(
        self, identity: dict, method: str, path: str, body: dict | None, patient: bool | float = False
    ) -> tuple[int, Any]:
        data = json.dumps(body).encode("utf-8") if body is not None else b""
        headers = {
            "Authorization": f"Bearer {identity['jwt']}",
            **self.signature_headers(method, self._under + path, data, counted=True),
        }
        return self._sender(patient)(method, path, data if body is not None else None, headers)

    def _sender(self, patient: bool | float) -> Send:
        """The transport for one request: the instance's, waited on for longer when the engine may hold it."""
        if self._own_send is not None or patient is False:
            return self._send
        held = PATIENT_SECONDS if patient is True else max(0.0, float(patient)) + self._timeout
        return http_sender(self.url, max(self._timeout, min(held, PATIENT_SECONDS)))

    def _post(self, path: str, body: dict) -> dict:
        """A call the instance makes for itself (enrol, renew, rotate): its answer, or the right kind of error."""
        status, answer = self._send("POST", path, json.dumps(body).encode("utf-8"), {})
        if status == 200 and isinstance(answer, dict):
            return answer
        detail = (answer.get("error") if isinstance(answer, dict) else None) or f"HTTP {status}"
        if status >= 500 or status == 429:
            raise EngineUnavailable(f"POST {path}: {detail}")
        raise IntegrationError(f"POST {path}: {detail}", answer.get("code") if isinstance(answer, dict) else None)

    # ---- enrolling, renewing, rotating -----------------------------------------------------

    def _now(self) -> datetime:
        """The time by this instance's clock: what its statements are dated with."""
        return datetime.fromtimestamp(self.clock(), UTC)

    def _ensure(self) -> dict:
        """What the engine last said of this instance, good for a request now: enrolled, its JWT not about to run
        out, its certificate not about to lapse. Enrolling and rotating are done under the store's hold."""
        with self._keeping:
            now = self.clock()
            identity = self._identity
            if identity is None or self._lapsing(identity, now):
                with self._held():
                    return self._made_good()
            if identity["expiresAt"] - now < RENEW_EARLY_SECONDS:
                identity = self._renew()
            return identity

    def _made_good(self) -> dict:
        """Under the hold: enrolled, its certificate not about to lapse, as the engine says now. Another holder of the
        key may have enrolled it, or replaced it, while this one waited: then this one renews with the key there is."""
        identity = self._identity
        if identity is None or self._moved(identity):
            identity = self._start()
        if self._lapsing(identity, self.clock()):
            identity = self._rotate(identity)
        return identity

    def _lapsing(self, identity: dict, now: float) -> bool:
        """Whether the key's certificate is to be replaced now: fewer than 24 hours of it left, or for a certificate
        shorter than two days that this instance was given whole (enrolled, or its key replaced), half of it. One
        it only renewed with (after a restart) has an unknown length: replaced at 24 hours, as a long one is."""
        left = _lapses(identity) - now
        known = self._certificate is not None and self._certificate[0] == identity["certifiedUntil"]
        length = self._certificate[1] if known and self._certificate is not None else float("inf")
        return left < min(ROTATE_EARLY_SECONDS, length / 2)

    def _certified(self, identity: dict) -> dict:
        """Note a certificate this instance was just given whole: its length is what is left of it now."""
        self._certificate = (identity["certifiedUntil"], max(_lapses(identity) - self.clock(), 0.0))
        return identity

    def _renewed(self, stale: dict) -> dict:
        """A JWT newer than the one the engine turned away: renewed once, by whichever caller gets here first."""
        with self._keeping:
            if self._identity is not None and self._identity is not stale:
                return self._identity
            return self._renew()

    def _moved(self, identity: dict) -> bool:
        """Whether the store's key is no longer the one the engine last named this instance by: another holder of the
        key replaced it."""
        return identity.get("instanceFp") != self.fingerprint

    def _number(self) -> int:
        """The next number for a request: the store's own count, when processes share it; else this process's."""
        shared: Callable[[], int] | None = getattr(self.keys, "next_number", None)
        return int(shared()) if shared is not None else _next_number(self._counted_as)

    def _held(self) -> AbstractContextManager:
        """The store's hold while this instance enrols or replaces its key, when processes share it; else none but
        this object's own lock."""
        hold: Callable[[], AbstractContextManager] | None = getattr(self.keys, "holding", None)
        return hold() if hold is not None else nullcontext()

    def _start(self) -> dict:
        """Get a first JWT: with the instance's key if it is enrolled already; with the key a rotation was moving
        to, if the engine made that rotation and this side never heard; else by enrolling with the token.

        Only the engine's own word that it doesn't know a key (not_enrolled) moves this on to the next way: anything
        else it turns a renewal away for (a clock too far off, an address that isn't the engine's) is raised as it
        is, and the keys are left as they were. The key a rotation was moving to is tried where it is, and takes the
        instance's key's place only once the engine has taken it: the key the engine certified is never written over
        on a guess."""
        try:
            return self._renew()
        except IntegrationError as e:
            if e.code != NOT_ENROLLED:
                raise
        if self.keys.has_next():
            try:
                identity = self._renew(self.keys.next_key())
            except IntegrationError as e:
                if e.code != NOT_ENROLLED:
                    raise
            else:
                self.keys.promote()
                return self._certified(identity)
        return self._enroll()

    def _enroll(self) -> dict:
        token = self.enrollment_token() if callable(self.enrollment_token) else self.enrollment_token
        if not isinstance(token, str) or not token:
            raise IntegrationError(
                "this instance isn't enrolled at the policy engine, and was given no enrollment token to enroll with: "
                "an operator issues one for this agent at the engine",
                "not_enrolled",
            )
        group, agent = _enrollment_names(token)
        key = self.keys.key()
        token_hash = "sha256:" + hashlib.sha256(token.encode("utf-8")).hexdigest()
        body = {"group": group, "agent": agent, "key": public_hex(key), "tokenHash": token_hash}
        made = statement("instance.enrolled", body, f"group:{group}", self._now())
        answer = self._post("/v1/enrol", {"statement": made, "signature": sign(key, made), "token": token})
        self._identity = self._certified(_identity("/v1/enrol", answer))
        log.info("enrolled at the policy engine as agent %s of group %s", agent, group)
        return self._identity

    def _renew(self, key: InstanceKey | None = None) -> dict:
        """A fresh JWT, for the instance's key; or for the key given: the one a rotation was moving to."""
        key = self.keys.key() if key is None else key
        asked = self._post("/v1/instances/challenge", {"instanceFp": fingerprint_of(key.public_key())})
        challenge = asked.get("challenge")
        if not isinstance(challenge, str) or not challenge:
            raise PolicyServiceError("POST /v1/instances/challenge: the engine's answer has no challenge to sign")
        answer = self._post("/v1/instances/token", {"challenge": challenge, "signature": sign_text(key, challenge)})
        self._identity = _identity("/v1/instances/token", answer)
        log.debug("the policy engine renewed this instance's token")
        return self._identity

    def rotate(self) -> dict:
        """Replace this instance's key with a new one, signed with both; the engine certifies the new key afresh.

        Another holder of the key that replaced it just now has done it: this one renews with the new key.

        Returns:
            What the engine says of the instance then.
        """
        with self._keeping, self._held():
            identity = self._identity or self._start()
            if self._moved(identity):
                return self._start()
            return self._rotate(identity)

    def _rotate(self, identity: dict) -> dict:
        with self._keeping:
            current, new = self.keys.key(), self.keys.next_key()
            body = {"instanceFp": fingerprint_of(current.public_key()), "key": public_hex(new)}
            made = statement("instance.rotated", body, f"group:{identity['group']}", self._now())
            signatures = {"current": sign(current, made), "next": sign(new, made)}
            try:
                answer = self._post("/v1/instances/rotate", {"statement": made, "signatures": signatures})
            except EngineUnavailable:
                # no answer: the engine may have taken the new key all the same. Found out now, as a start finds it
                # (the current key, else the new one), not left until a restart; an engine still down raises again
                log.info("the policy engine's answer to replacing this instance's key was lost: finding which it has")
                return self._start()
            self._identity = self._certified(_identity("/v1/instances/rotate", answer))
            self.keys.promote()
            log.info("the policy engine certified this instance's new key: its key was replaced")
            return self._identity


def answered(method: str, path: str, status: int, answer: dict | None) -> tuple[int, dict | None]:
    """Return the engine's answer to a signed request, or raise the right kind of error for it.

    Args:
        method: The request's method.
        path: The request's path.
        status: The answer's HTTP status.
        answer: The answer's JSON.

    Raises:
        EngineUnavailable: A 429, a 5xx, or a code that means "ask again".
        IntegrationError: Any other code: the integration is wrong.
    """
    said = answer if isinstance(answer, dict) else {}
    code = said.get("code")
    if status == 429 or status >= 500 or code in UNAVAILABLE:
        raise EngineUnavailable(f"{method} {path}: {said.get('error') or f'HTTP {status}'}")
    if code:
        raise IntegrationError(f"{method} {path}: {said.get('error')}", code)
    return status, answer


def _identity(path: str, answer: dict) -> dict:
    """What the engine said of this instance, as every later request reads it: its JWT, when that runs out, and
    when its certificate lapses. Raises PolicyServiceError for an answer without them, where it arrives, so a
    wrong answer never surfaces later as a KeyError in the middle of a payment."""
    expires, certified = answer.get("expiresAt"), answer.get("certifiedUntil")
    readable = isinstance(answer.get("jwt"), str) and isinstance(expires, int | float) and not isinstance(expires, bool)
    if readable and isinstance(certified, str):
        try:
            _lapses(answer)
        except ValueError:
            readable = False
        else:
            return answer
    raise PolicyServiceError(
        f"POST {path}: the engine's answer isn't an instance's identity (jwt, expiresAt, certifiedUntil)"
    )


def _lapses(identity: dict) -> float:
    """When the instance's certificate lapses, as the engine last said: in seconds."""
    return datetime.fromisoformat(identity["certifiedUntil"].replace("Z", "+00:00")).timestamp()
