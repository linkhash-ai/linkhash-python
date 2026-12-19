"""A vault, reached by its address: one request to authorize, signed with the instance's key and carrying the engine's
approval (with the policy's proof when the vault asks for it: `policy_proof_needed`). Once the action is signed, before
it is sent, a request to check it (no approved countersignature, nothing is sent); once the outcome is known, a request
to countersign it; and reads of what the vault made.

Every countersignature the vault answers with is checked here before it is kept: signed with the vault's identity key
(as GET /v1/identity gives it), of the type asked for, and over this decision (and, settled, this receipt). It names
the vault it is by as the vault's identity does. One that doesn't check is no countersignature."""

from __future__ import annotations

import json
import urllib.parse

from linkhash.core.errors import EngineUnavailable, PolicyServiceError
from linkhash.core.vault import check_countersignature

from ._address import service_address, shown
from ._connection import EngineConnection
from ._on_threads import on_thread
from ._transport import Send, http_sender

AUTHORIZE_PATH, CHECK_PATH, COUNTERSIGN_PATH, READ_PATH = "/v1/authorize", "/v1/check", "/v1/countersign", "/v1/read"
# what a request to the vault and its answer carry, named when they would cross a network unencrypted
VAULT_CARRIES = "the decision tokens, what the vault is asked to sign and its answers"
PROOF_NEEDED = "policy_proof_needed"
APPROVED, SETTLED = "vault.approved", "vault.settled"  # the types of the countersignatures it is asked for
MISMATCH, NOT_YET, UNSUPPORTED = "countersign_mismatch", "not_settled_yet", "countersign_unsupported"
# the vault's codes for a receipt not signed with a key the approval allows: final, as a mismatch is
NOT_APPROVED_RECEIPT = ("receipt_unsigned", "receipt_key_not_approved", "receipt_signature_invalid")


class NotCountersigned(PolicyServiceError):
    """The vault didn't countersign a signed action before it was sent (it isn't the action approved, or isn't signed
    with the approved key), or what it answered isn't its countersignature of it: it isn't sent."""


class OutcomeMismatch(PolicyServiceError):
    """The vault says the outcome isn't the action approved: it isn't countersigned. Its reason is the vault's."""


class ReceiptNotApproved(PolicyServiceError):
    """The vault won't countersign the receipt: it isn't signed, or isn't signed with a key the approval allows (its
    `code` says which). Asking again changes nothing: the vault keeps it as it keeps a mismatch.

    Args:
        message: The vault's reason.
        code: The vault's code: `receipt_unsigned`, `receipt_key_not_approved` or `receipt_signature_invalid`.
    """

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


class OutcomeNotSettledYet(PolicyServiceError):
    """The vault couldn't tell yet whether the outcome settled as approved: ask again later."""


class OutcomeUncheckable(PolicyServiceError):
    """The vault doesn't countersign this rail's outcomes (a Stripe token's): it says nothing either way, and isn't
    asked again. Its reason is the vault's."""


class RemoteVault:
    """A vault, reached by its address, as an agent's instance asks it.

    Args:
        url: The vault's address: http(s), with no user, password, query or fragment.
        instance: The agent's instance (or what sends for it): each request is signed with its key.
        timeout: Seconds each request is waited on, from sending it to the last byte of its answer.
        send: A transport of your own in place of HTTP.

    Raises:
        ValueError: The address isn't one.
    """

    def __init__(self, url: str, *, instance: EngineConnection, timeout: float = 5.0, send: Send | None = None) -> None:
        self.url, self.instance = service_address(url, "the vault's address", carries=VAULT_CARRIES), instance
        # a path in the address goes in front of every request's path, and is signed with it
        self._under = urllib.parse.urlsplit(self.url).path.rstrip("/")
        self._send = send or http_sender(self.url, timeout)
        self._addresses: dict[tuple, dict] = {}
        self._identity: dict | None = None

    def __repr__(self) -> str:
        return f"RemoteVault({shown(self.url)!r})"

    def identity(self) -> dict:
        """Return the vault's id and identity key (`{"vaultId", "key", ...}`), what its countersignatures are checked
        against. Asked once, and kept.

        Raises:
            EngineUnavailable: The vault didn't say (an answer without a string `vaultId` and `key` says nothing).
        """
        said = self._identity  # read once: another thread may drop it to have it asked again
        if said is None:
            status, answer = self._send("GET", "/v1/identity", None, {})
            said = answer if status == 200 and isinstance(answer, dict) else {}
            if not isinstance(said.get("vaultId"), str) or not isinstance(said.get("key"), str):
                raise EngineUnavailable(f"the vault didn't say who it is: HTTP {status}")
            self._identity = said
        return said

    def countersignature_problem(self, found: object, kind: str, claims: dict, **over: str | None) -> str | None:
        """Return what is wrong with a countersignature the vault answered with, or None when it is the vault's.

        It is checked against the vault's identity key, for its type, the approval's decision and action, and what
        else is given (`receipt_hash`), and it must name this vault. One that fails is checked once more against the
        identity asked again: the vault may have replaced its key since it was first asked.

        Args:
            found: The countersignature.
            kind: Its type: `vault.approved` or `vault.settled`.
            claims: The approval's claims.
            **over: More it must be over, as `check_countersignature()` takes it.

        Raises:
            EngineUnavailable: The vault didn't say who it is.
        """
        problem = self._problem(found, kind, claims, over)
        if problem is not None:
            self._identity = None
            problem = self._problem(found, kind, claims, over)
        return problem

    def _problem(self, found: object, kind: str, claims: dict, over: dict) -> str | None:
        identity = self.identity()
        problem = check_countersignature(
            found,
            identity["key"],
            kind=kind,
            decision_id=_text(claims.get("decisionId")),  # a claim missing is one no countersignature is over
            action_hash=_text(claims.get("actionHash")),
            **over,
        )
        if problem is None and found["statement"].get("by") != identity["vaultId"]:  # type: ignore[index]
            return "it names another vault"
        return problem

    def key_of(self, capability: str, kind: str, network: str | None = None) -> dict:
        """Return what the vault's key for this capability is, publicly, for one kind (`{"address", ...}`).

        Args:
            capability: What pays, as the engine names it.
            kind: What the key signs, such as `x402-evm`.
            network: The network, where the kind needs one.

        Raises:
            PolicyServiceError: The vault doesn't hold it.
        """
        found = (capability, kind, network)
        if found not in self._addresses:
            query = {"instrument": capability, "kind": kind, **({"network": network} if network else {})}
            status, answer = self._send("GET", "/v1/address?" + urllib.parse.urlencode(query), None, {})
            if status != 200 or not isinstance(answer, dict):
                raise PolicyServiceError(f"the vault doesn't hold {capability} for {kind}")
            self._addresses[found] = answer
        return self._addresses[found]

    def address(self, capability: str, kind: str = "x402-evm") -> str:
        """Return the public address of the key the vault uses for this capability.

        Args:
            capability: What pays, as the engine names it.
            kind: What the key signs.
        """
        address = self.key_of(capability, kind).get("address")
        if not isinstance(address, str) or not address:
            raise PolicyServiceError(f"the vault's answer names no address for {capability} ({kind})")
        return address

    def _proof(self, claims: dict) -> dict:
        """The statement that published the token's policy, from the engine: the vault checks it itself.

        Raises:
            EngineUnavailable: The engine didn't answer (no answer, 429 or 5xx).
            PolicyServiceError: The engine answered, and gave no proof: the policy isn't one it published.
        """
        group, version = claims.get("group"), claims.get("policyVer")
        if not isinstance(group, str) or not isinstance(version, int | str) or isinstance(version, bool):
            raise PolicyServiceError("the approval names no policy whose proof the vault could be given")
        # the engine gives a policy's proof to anyone: asked unsigned
        path = f"/v1/policies/{urllib.parse.quote(group, safe='')}/{urllib.parse.quote(str(version), safe='')}/proof"
        status, answer = self.instance.read(path)
        if status == 200 and isinstance(answer, dict):
            return answer
        if status == 429 or status >= 500:
            raise EngineUnavailable(f"the engine couldn't give the proof that the policy was published: HTTP {status}")
        raise PolicyServiceError(f"the engine gave no proof that the policy was published: HTTP {status}")

    def _post(self, path: str, body: dict) -> tuple[int, dict | None]:
        data = json.dumps(body).encode("utf-8")
        # signed over the path as sent: a path in the vault's address is in front of it
        return self._send("POST", path, data, self.instance.proof_headers("POST", self._under + path, data))

    def _asked(self, path: str, body: dict, claims: dict) -> tuple[int, dict | None]:
        status, answer = self._post(path, body)
        # Once per published policy: the vault asks for the proof that its people published it.
        if status == 409 and isinstance(answer, dict) and answer.get("code") == PROOF_NEEDED:
            status, answer = self._post(path, {**body, "policyProof": self._proof(claims)})
        return status, answer

    async def aidentity(self) -> dict:
        """Return the vault's identity as `identity()` does, on a thread."""
        return await on_thread(self.identity)

    async def acheck(self, body: dict, claims: dict) -> dict:
        """Ask the vault to check a signed action as `check()` does, on a thread.

        Args:
            body: What the vault is sent.
            claims: The approval's claims.
        """
        return await on_thread(self.check, body, claims)

    async def acountersign(self, body: dict, claims: dict) -> dict:
        """Ask the vault to countersign a settled outcome as `countersign()` does, on a thread.

        Args:
            body: What the vault is sent.
            claims: The approval's claims.
        """
        return await on_thread(self.countersign, body, claims)

    def authorize(self, body: dict, claims: dict) -> dict:
        """Return the vault's authorization of this action: what the rail needs, with its approved countersignature.

        Args:
            body: What the vault is sent: `kind`, the engine's approval as `token`, the intent and offer, and what to
                sign.
            claims: The approval's claims.

        Raises:
            PolicyServiceError: The vault doesn't authorize it.
        """
        self.identity()  # what its countersignature is checked against, asked first
        status, answer = self._asked(AUTHORIZE_PATH, body, claims)
        if status != 200 or not isinstance(answer, dict):
            raise PolicyServiceError(f"the vault didn't authorize it: HTTP {status}" + _detail(answer))
        if "countersignature" in answer:
            problem = self.countersignature_problem(answer["countersignature"], APPROVED, claims)
            if problem is not None:
                raise PolicyServiceError(f"the vault's answer isn't its countersignature of this payment ({problem})")
        return answer

    def check(self, body: dict, claims: dict) -> dict:
        """Return the vault's approved countersignature of an action already signed, before it is sent.

        Args:
            body: What the vault is sent: `kind`, `token`, the intent and offer, and what was signed.
            claims: The approval's claims.

        Raises:
            NotCountersigned: The vault refuses it, or what it answers isn't its countersignature of it.
            EngineUnavailable: It can't be reached, or didn't say who it is.
        """
        self.identity()  # what its countersignature is checked against, asked first: asked once, and kept
        answer = _checked(*self._asked(CHECK_PATH, body, claims))
        problem = self.countersignature_problem(answer["countersignature"], APPROVED, claims)
        if problem is not None:
            raise NotCountersigned(f"the vault's answer isn't its countersignature of this payment ({problem})")
        return answer

    def read(self, body: dict, claims: dict) -> dict:
        """Return what the agent reads, through the vault, of what an approval made (a card's charges).

        Args:
            body: What the vault is sent, with `read` naming what is read.
            claims: The approval's claims.

        Raises:
            PolicyServiceError: The vault didn't answer.
        """
        status, answer = self._asked(READ_PATH, body, claims)
        if status != 200 or not isinstance(answer, dict):
            raise PolicyServiceError(f"the vault didn't answer: HTTP {status}" + _detail(answer))
        return answer

    def countersign(self, body: dict, claims: dict) -> dict:
        """Return the vault's settled countersignature of a settled outcome (`{"statement", "signature"}`).

        Args:
            body: What the vault is sent: `kind`, `token` and the settled `receipt`.
            claims: The approval's claims.

        Raises:
            OutcomeMismatch: The vault says it isn't the action approved.
            OutcomeNotSettledYet: It can't tell yet.
            OutcomeUncheckable: It doesn't countersign this rail's outcomes.
            ReceiptNotApproved: The receipt isn't signed with a key the approval allows.
            NotCountersigned: What it answered isn't its settled countersignature of this receipt.
            EngineUnavailable: It can't be reached, or didn't say who it is.
            PolicyServiceError: Anything else.
        """
        self.identity()  # what its countersignature is checked against, asked first
        found = _countersigned(*self._asked(COUNTERSIGN_PATH, body, claims))
        receipt = body.get("receipt")
        hashed = receipt.get("receiptHash") if isinstance(receipt, dict) else None
        problem = self.countersignature_problem(found, SETTLED, claims, receipt_hash=_text(hashed))
        if problem is not None:
            raise NotCountersigned(f"the vault's answer isn't its settled countersignature of this receipt ({problem})")
        return found


def _checked(status: int, answer: object) -> dict:
    if status == 200 and isinstance(answer, dict) and isinstance(answer.get("countersignature"), dict):
        return answer
    if status == 429 or status >= 500:  # the vault, or what is in front of it, can't answer now: it refused nothing
        raise EngineUnavailable(f"the vault couldn't check it: HTTP {status}" + _detail(answer))
    raise NotCountersigned(f"the vault didn't countersign it: HTTP {status}" + _detail(answer))


def _countersigned(status: int, answer: object) -> dict:
    if status == 200 and isinstance(answer, dict) and isinstance(answer.get("countersignature"), dict):
        return answer["countersignature"]
    if status == 429 or status >= 500:  # the vault, or what is in front of it, can't answer now: nothing was said
        raise EngineUnavailable(f"the vault couldn't countersign now: HTTP {status}")
    code = answer.get("code") if isinstance(answer, dict) else None
    said = str(answer.get("error")) if isinstance(answer, dict) else ""
    if code == MISMATCH:
        raise OutcomeMismatch(said)
    if code == NOT_YET:
        raise OutcomeNotSettledYet(said)
    if code == UNSUPPORTED:
        raise OutcomeUncheckable(said)
    if code in NOT_APPROVED_RECEIPT:
        raise ReceiptNotApproved(said, code)
    raise PolicyServiceError(f"the vault didn't countersign: HTTP {status}" + _detail(answer))


def _text(value: object) -> str:
    """A claim as a countersignature is checked against it: a string; one that isn't matches no countersignature."""
    return value if isinstance(value, str) else ""


def _detail(answer: object) -> str:
    detail = answer.get("error") if isinstance(answer, dict) else None
    return f" ({detail})" if detail else ""
