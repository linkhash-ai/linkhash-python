"""policy(url=...): a policy that a policy engine decides, in place of limits written in the agent's code.

    from linkhash.provo import pay, policy, setup

    limits = policy(url="https://policy.example.com")
    rails = setup("provo.json", policy=limits)
    p = pay(url, rails=rails, idempotency_key="k1", prev_hash=last)

The engine holds one policy for each agent group, written and signed by the group's people. A policy made with the
engine's address puts every payment to it: the engine alone decides, counts what it approves and signs its verdict,
and the receipt names the engine's policy and keeps its signed approval. To keep limits of your own as well, make them a
second policy and give both: setup(policy=[yours, the engine's]).

What the engine knows this agent's instance by: a key the instance makes and keeps in a file, or in a store of yours
such as a KMS (instance_key; a store is given in code only), an enrollment token an operator issued for the agent,
needed once (enrollment_token), and what pays (instrument). Each is given to policy(), or kept in the config's policy
section, read only when its url is this engine's, so a token is never sent to another:

    "policy": {"url": "https://policy.example.com", "enrollment_token": {"env": "PROVO_ENROLLMENT_TOKEN"},
               "instance_key": "keys/instance.json", "instrument": "research-wallet"}

policy(url=...) asks the engine once as it is made: the instance enrolls, or shows that it is enrolled, and learns its
policy's id. A setup the engine turns away raises IntegrationError there. An engine that can't be reached then is
logged, and the policy is made all the same: it refuses every payment until the engine answers.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from linkhash.core.errors import EngineUnavailable
from linkhash.core.services import Instance
from linkhash.core.services.protocol import Send

from .._policy import Policy
from ..config._policy import _engine_url, _policy_engine, shown
from ..config._reading import _find, _read
from ._policy_engine import RemoteEngine
from ._settings import settings_of

if TYPE_CHECKING:
    import os
    from collections.abc import Mapping

    from ..config._records import _PolicyEngine

log = logging.getLogger("linkhash.provo")


class RemotePolicy(Policy):
    """A policy a policy engine decides: what `policy(url=...)` makes. Give it where the rails are set up or attached.

    Its `policy_id` is the engine's own id for the policy of this agent's group (the engine's address, on a refusal
    made before the engine first answered). `spent` and `held` are this run's payments only: the engine keeps the
    counts that decide, and `left` is None. What became of an ask (`asked()`, `wait_for_answer()`) is the engine's.

    Args:
        url: The engine's address.
        engine: What asks it (its instance is `engine.instance`), which is also its decider.
    """

    engine: RemoteEngine

    def __init__(self, url: str, engine: RemoteEngine) -> None:
        super().__init__(policy_id=url, decider=engine)
        self.url, self.engine = url, engine

    @property
    def policy_id(self) -> str:
        """The engine's id for this agent's group's policy, once it has said; until then its address."""
        return self.engine.known_policy_id or self.url

    def __repr__(self) -> str:
        return f"RemotePolicy({shown(self.url)!r})"


def remote_policy(
    url: str,
    settings: Mapping[str, Any],
    config: str | os.PathLike[str] | dict | None,
    *,
    send: Send | None = None,
) -> RemotePolicy:
    """Return the engine's policy for this agent, by the engine's address: what policy(url=...) returns.

    The instance enrolls, or shows that it is enrolled, once, here: a setup the engine turns away raises
    IntegrationError; an engine that can't be reached is logged, and the policy is made all the same (it refuses
    every payment until the engine answers). Its settings are read first.

    Raises:
        TypeError: A setting it doesn't take.
        ValueError: An address that isn't one, or a setting it can't read.
    """
    address = _engine_url(url, "policy(url=)")
    section = _section(address, config)
    read = settings_of(
        address,
        settings,
        dict(section.settings) if section is not None else None,
        section.base if section is not None else None,
    )
    held = read.instance_key
    instance = (
        Instance(address, key_file=held, enrollment_token=read.enrollment_token, send=send)
        if isinstance(held, Path)
        else Instance(address, keys=held, enrollment_token=read.enrollment_token, send=send)
    )
    engine = RemoteEngine(instance, instrument=read.instrument)
    made = RemotePolicy(address, engine)
    try:
        known = engine.instance.identity  # the instance enrolls, or shows that it's enrolled: asked once, here
    except EngineUnavailable as e:
        known = None
        log.warning(
            "policy(url=%s): the policy engine couldn't be reached (%s). The policy is made, and refuses every "
            "payment until the engine answers.",
            shown(address),
            e,
        )
    _say(made, known)
    return made


def _section(address: str, config: str | os.PathLike[str] | dict | None) -> _PolicyEngine | None:
    """Return the config's policy section if it is for this engine, else None.

    With no `config`, reads the file `setup()` would find; no file means no section.
    """
    if config is None:
        try:
            config = _find()
        except ValueError:
            return None
    raw, base = _read(config)
    if "policy" not in raw:
        return None
    found = _policy_engine(raw["policy"], base)
    if found.url != address:
        log.info("policy(url=%s): the config's policy section is for %s: not used", shown(address), shown(found.url))
        return None
    return found


def _say(made: RemotePolicy, known: dict | None) -> None:
    """Say, once, who decides. known: what the engine said of this instance, or None when it couldn't be reached."""
    whose = (
        f'policy "{known.get("policyId")}" of group "{known.get("group")}", for agent "{known.get("agent")}"'
        if known
        else "not reached yet"
    )
    log.info("policy(url=%s): the policy engine decides every payment under this policy (%s).", shown(made.url), whose)
