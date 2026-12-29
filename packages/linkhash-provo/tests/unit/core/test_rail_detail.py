"""What of a rail's detail a receipt may carry (PRF): the rail's own keys, with short plain values, and lists of ids
in full."""

from linkhash.provo.spec.receipt import allowed_detail

KEYS = frozenset({"note", "ids"})


def test_a_long_text_is_dropped_and_named_and_a_list_of_ids_is_kept_whole():
    """Catches any long text (an error page, say) signed into a receipt, or a list of ids cut to fewer."""
    longest, ids = "x" * 256, ",".join(f"id_{n}" for n in range(100))
    kept, _ = allowed_detail({"note": longest, "ids": ids}, KEYS, id_lists=frozenset({"ids"}))
    assert kept == {"note": longest, "ids": ids}
    kept, _ = allowed_detail({"note": longest + "x", "ids": ids}, KEYS, id_lists=frozenset({"ids"}))
    assert kept == {"ids": ids, "dropped": ["note"]}
    kept, _ = allowed_detail({"note": "ok", "ids": ids}, KEYS)
    assert kept == {"note": "ok", "dropped": ["ids"]}
