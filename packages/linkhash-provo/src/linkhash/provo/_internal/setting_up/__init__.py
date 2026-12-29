"""`setup()`: every rail's clients from one config, attached to Provo with one receipt key.

    from linkhash import provo

    rails = provo.setup("provo.json", policy=limits)  # or policy=provo.NO_POLICY
    p = provo.pay(url, rails=rails, idempotency_key="k1", prev_hash=last)

The config is a JSON file, or the same as a dict. Its schema is specs/provo-config.schema.json; the developer guide
describes each field. No key is written in the config: each is named by where it is kept.
"""
