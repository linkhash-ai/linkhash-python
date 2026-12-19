"""p.response, read the same way on every rail (provo.Reply): what you set in your own payment() block, your value as
it is or an HTTP reply as one, and no reply at all. Each rail's own replies, and the reply a rail fills in for your
own block, are tested with that rail."""

import pytest
from support.sdks import needs

from linkhash.provo import Reply, payment


def block(key):
    return {"agent_name": "a", "idempotency_key": key, "prev_hash": None}


def test_no_reply_is_a_reply_that_says_so():
    """Catches p.response being None when no reply came (every read would need a check first), or json() then
    returning something instead of saying why it can't."""
    with payment(**block("k1")) as p:
        pass
    assert isinstance(p.response, Reply) and p.response.raw is None and p.response.status_code is None
    assert p.response.headers == {} and p.response.text == ""
    with pytest.raises(ValueError, match="no reply came"):
        p.response.json()


def test_a_value_you_set_reads_as_data():
    """Your own value (a card step's answer, or what you set in your block) as it is: data through json(), text as
    text. Catches it left raw (no json() to call), or read as something else."""
    with payment(**block("k2")) as p:
        p.response = {"forecast": "sun"}
    assert isinstance(p.response, Reply) and p.response.raw == {"forecast": "sun"}
    assert p.response.json() == {"forecast": "sun"} and p.response.status_code is None
    with payment(**block("k3")) as p:
        p.response = '{"forecast": "rain"}'
    assert p.response.json() == {"forecast": "rain"} and p.response.text == '{"forecast": "rain"}'


def test_a_value_that_isnt_json_says_what_it_is():
    """Catches json() on a value that isn't data returning it anyway, or failing without saying what it holds."""
    with payment(**block("k4")) as p:
        p.response = RuntimeError("the merchant hung up")
    assert isinstance(p.response.raw, RuntimeError)
    with pytest.raises(ValueError, match="RuntimeError, not JSON"):
        p.response.json()


@needs("httpx")
def test_an_http_reply_you_set_reads_as_one():
    """httpx's (or requests') Response, set in your own block, reads as the HTTP reply it is: its status, headers and
    body. Catches it read as your own value (no status, json() refusing it)."""
    import httpx

    with payment(**block("k5")) as p:
        p.response = httpx.Response(201, json={"id": "ord_1"}, headers={"X-Trip": "t1"})
    assert p.response.status_code == 201 and p.response.headers["X-Trip"] == "t1"
    assert p.response.json() == {"id": "ord_1"} and isinstance(p.response.raw, httpx.Response)
