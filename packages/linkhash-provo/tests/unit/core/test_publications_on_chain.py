"""Reading publications from the medium (Linked records §4.3): provo.check_written() asks an EVM node whether each
publication record's transaction is there as the record says, from the publisher's address, and whether the address
has written any that weren't shown. The node is a local stand-in (support.evm_node)."""

from support.evm_node import EvmNode
from support.publications import MEDIUM, PUBLISHER, records, written
from support.rpc_node import down_url

from linkhash.provo import Written, check_written


def anchor(n: int) -> dict:
    return {"anchorId": f"anch_{n}", "anchorHash": "sha256:" + f"{n:02x}" * 32}


def three() -> list[dict]:
    return records([{"acme": {"travel": anchor(n)}} for n in (1, 2, 3)])["acme", "travel"]


def read(publications, answers: dict | None = None, publisher: str = PUBLISHER, sent: int | None = None) -> Written:
    """check_written() against a node that has these publications, with answers in place of its own."""
    node = EvmNode({**written([p for p in publications if isinstance(p, dict)], sent=sent), **(answers or {})})
    return check_written(publications, publisher, node.url)


def changed(publications, **fields):
    """A node's answer for a transaction, as written() gives it, with these fields changed in the second one's."""
    honest = written(publications)["eth_getTransactionByHash"]

    def answer(method, params):
        sent = honest(method, params)
        return {**sent, **fields} if params[0] == publications[1]["transaction"] else sent

    return {"eth_getTransactionByHash": answer}


def test_publications_all_written_are_found_with_the_newest_one_s_time():
    """Catches publications that are on the medium reported missing, the time taken from the record instead of the
    block, and the publisher's address compared by letter case."""
    publications = three()
    found = read(publications)
    assert found == Written(ok=True, count=3, newest_at="2026-11-27T10:00:24Z"), found.error
    late = [{**p, "publishedAt": "2031-01-01T00:00:00.000Z"} for p in publications]  # what the writer says: unread
    assert read(late).newest_at == "2026-11-27T10:00:24Z"
    assert read(publications[::-1], publisher=PUBLISHER.upper().replace("0X", "0x")).ok  # any order, any case
    since = read(publications[1:])  # those since an earlier check: the address has sent 3, the newest given is 3
    assert since.ok and since.count == 2


def test_a_publication_withheld_is_caught_by_the_address_s_count():
    """The address writes nothing but publications, so its transaction count is how many there are. Catches a newer
    publication, or any other transaction from the address, left out of what is shown."""
    publications = three()
    found = read(publications[:2], sent=3)
    assert not found.ok and found.error == "the address has written 3 publications, 2 were given"
    assert found.count == 2 and found.broken_at is None
    window = read(publications[1:], sent=5)
    assert window.error == "the address has written 5 publications, 2 were given (numbers 2 to 3)"
    fewer = read(publications, sent=2)  # a node that hasn't caught up, or a count that isn't the publisher's
    assert not fewer.ok and fewer.error == "the address has written 2 publications, 3 were given"
    hole = read([publications[0], publications[2]])
    assert not hole.ok and hole.error == "publication 2 is missing" and hole.broken_at == "publication 3"
    nothing = read([], sent=1)  # no record names the medium, so no reader can say none was written: not a pass
    assert not nothing.ok and "no publication records were given" in str(nothing.error)


def test_a_transaction_that_isn_t_the_publication_is_caught():
    """Catches a transaction from another sender, one carrying another top hash, one sent in another place in the
    address's run, one not in a block yet, and one the medium doesn't have."""
    publications = three()
    for fields, said in (
        ({"from": "0x" + "ee" * 20}, "its transaction was sent from '0xeeee"),
        ({"input": "0x" + "00" * 68}, "its transaction doesn't carry its top hash and the one before it"),
        ({"input": "0x"}, "its transaction doesn't carry its top hash and the one before it"),
        ({"nonce": "0x7"}, "its transaction is number 7 from the address, the record says 1"),
        ({"blockNumber": None}, "its transaction isn't in a block yet"),
    ):
        found = read(publications, changed(publications, **fields))
        assert not found.ok and said in str(found.error), fields
        assert found.broken_at == "publication 2" and found.count == 1 and found.newest_at is None
    honest = written(publications)["eth_getTransactionByHash"]
    unknown = publications[2]["transaction"]
    gone = read(publications, {"eth_getTransactionByHash": lambda m, p: None if p[0] == unknown else honest(m, p)})
    assert not gone.ok and gone.broken_at == "publication 3" and f"isn't on {MEDIUM}" in str(gone.error)
    relinked = [publications[0], {**publications[1], "prevTop": "sha256:" + "ab" * 32}, publications[2]]
    found = read(relinked, {"eth_getTransactionByHash": honest})  # the record says another prevTop than was written
    assert not found.ok and found.broken_at == "publication 2" and "doesn't carry its top hash" in str(found.error)


def test_the_publisher_is_the_caller_s_to_say_not_the_record_s():
    """Catches records that name their own writer passing when the caller knows another address."""
    publications = three()
    found = read(publications, publisher="0x" + "ee" * 20)
    assert not found.ok and found.broken_at == "publication 1" and found.count == 0
    assert "not from the publisher's address" in str(found.error)
    two = [publications[0], {**publications[1], "from": "0x" + "ee" * 20}, publications[2]]  # one run, one writer
    mixed = read(two)
    assert not mixed.ok and mixed.broken_at == "publication 2" and "not from the publisher's" in str(mixed.error)
    assert "isn't an EVM address" in str(read(publications, publisher="acme").error)


def test_another_chain_than_the_records_name_is_refused():
    """Catches the same transactions found on another chain passing, and a medium that isn't an EVM chain read."""
    publications = three()
    node = EvmNode(written(publications, chain_id=8453))
    found = check_written(publications, PUBLISHER, node.url)
    assert not found.ok and found.error == f"the node is of chain 8453, the publications say {MEDIUM}"
    assert node.calls == ["eth_chainId"]  # nothing else is asked of the wrong chain
    mixed = read([publications[0], {**publications[1], "medium": "eip155:1"}, publications[2]])
    assert not mixed.ok and mixed.broken_at == "publication 2" and "another medium" in str(mixed.error)
    named = read([{**p, "medium": "eip155:base"} for p in publications])
    assert not named.ok and named.error == "'eip155:base' isn't an EVM chain (eip155:<chain id>)"


def test_a_medium_of_a_kind_this_verifier_doesn_t_read_is_said_so():
    """The medium's namespace picks its reader, and eip155 is the only one. Catches publications on another kind of
    chain read as if EVM, passed unread, or raising."""
    publications = three()
    node = EvmNode(written(publications))
    for medium in ("solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1", "tvm:-3", "bip122:000000000019d6689c085ae165831e93"):
        found = check_written([{**p, "medium": medium} for p in publications], PUBLISHER, node.url)
        assert not found.ok and found.count == 0 and found.broken_at is None
        assert found.error == f"publications on {medium!r} can't be read here: this verifier reads eip155 networks"
    for medium in ("base", "eip155:", ":84532", None, 84532):
        found = check_written([{**p, "medium": medium} for p in publications], PUBLISHER, node.url)
        assert not found.ok and "its medium isn't a network's name" in str(found.error), medium
        assert found.broken_at == "publication 1"
    assert node.calls == []  # nothing is asked of a node for a medium that isn't read


def test_a_node_s_reply_over_16_mib_is_refused_not_read():
    """Catches a node's reply read to its end, however long: it is reported as a node that can't be read."""
    found = read(three(), {"eth_chainId": "0x" + "1" * 16 * 2**20})
    assert not found.ok and "the node can't be read" in str(found.error)
    assert "longer than 16,777,216 bytes" in str(found.error)


def test_a_node_that_can_t_be_read_and_records_that_aren_t_are_reported_never_raised():
    """Catches an exception out of check_written for a node that is down or answers nonsense, or a hostile record."""
    publications = three()
    down = check_written(publications, PUBLISHER, down_url())
    assert not down.ok and "the node can't be read" in str(down.error) and down.count == 0
    assert "the node can't be read" in str(check_written(publications, PUBLISHER, "ftp://node").error)
    for answers in (
        {"eth_chainId": None},
        {"eth_chainId": {"id": 84532}},
        {"eth_getTransactionByHash": "0x1"},
        {"eth_getTransactionByHash": lambda _m, _p: {"blockNumber": "0x1", "from": 7, "input": None, "nonce": []}},
        {"eth_getTransactionCount": None},
        {"eth_getTransactionCount": "many"},
        {"eth_getBlockByNumber": None},
        {"eth_getBlockByNumber": {"timestamp": "soon"}},
    ):
        found = read(publications, answers)
        assert not found.ok and found.error, answers
    node = EvmNode(written(publications))
    for hostile in (
        None,
        7,
        "{not json",
        {},
        {**publications[0], "transaction": "0x12"},
        {**publications[0], "nonce": 4},
    ):
        found = check_written([hostile], PUBLISHER, node.url)
        assert not found.ok and found.error and found.count == 0, hostile
    assert node.calls == []  # a record that isn't one is refused before the node is asked anything
    assert not check_written(None, PUBLISHER, down_url()).ok  # pyright: ignore[reportArgumentType]  (the point)
