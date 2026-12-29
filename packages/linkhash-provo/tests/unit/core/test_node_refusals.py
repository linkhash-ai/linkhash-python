"""A chain's node that answers with an HTTP error, as a public one does over its limit: the error is the caller's, and
the connection it came on is closed. One left open fails the test, as everywhere in the offline tests."""

import gc

import pytest
from support.rpc_node import NodeRefuses, RpcNode

from linkhash.provo.services import json_rpc


def over_its_limit(method, params):
    raise NodeRefuses(429)


def test_a_node_s_refusal_is_raised_with_its_connection_closed():
    with RpcNode(over_its_limit) as node:
        with pytest.raises(OSError, match="429"):
            json_rpc(node.url, "getHealth", [])
        gc.collect()
    assert node.methods == ["getHealth"]
