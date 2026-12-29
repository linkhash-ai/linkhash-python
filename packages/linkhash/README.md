# linkhash

[![CI](https://github.com/linkhash-ai/linkhash-python/actions/workflows/ci.yml/badge.svg)](https://github.com/linkhash-ai/linkhash-python/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/linkhash)](https://pypi.org/project/linkhash/)
[![Python versions](https://img.shields.io/pypi/pyversions/linkhash)](https://pypi.org/project/linkhash/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/linkhash-ai/linkhash-python/blob/main/LICENSE)

Signed records, each linked to the one before it. Anyone with the public key can tell if one was edited, forged, reordered, or removed from before the newest. Anchors show if the newest were removed too.

`linkhash` is the base of LinkHash's signed receipts. It keeps no state and knows nothing about payments. [`linkhash-provo`](https://github.com/linkhash-ai/linkhash-python/tree/main/packages/linkhash-provo) builds payment receipts on it.

**Status:** 0.1, alpha. The API may change.

```bash
pip install linkhash          # imported as linkhash.core
```

Python 3.12 or later. It depends on `cryptography` alone. The `linkhash[secp256k1]` extra adds what a secp256k1 key held in a `LocalSigner` needs (EVM chains, Tempo). It is imported only when used.

## Seal, then verify

A record type tells `verify()` how to read records of one kind: its `schemaVersion`, where it names its key, and any rules of its own. Here is a minimal one for records of the kind `"example/1"`, two records sealed into a chain, and the chain checked before and after an edit:

```python
from linkhash.core import LocalSigner, seal, verify


class Example:
    """How verify() reads an "example/1" record: the key that sealed it is in its "key" field."""

    schema = "example/1"

    def key_fingerprint(self, record):
        return record.get("key")

    def shape(self, record):
        return None if isinstance(record.get("key"), str) else "key: missing"

    def check(self, record, keys):
        return None

    def check_chain(self, records):
        return None


signer = LocalSigner.generate()  # an Ed25519 key; keep signer.seed() somewhere safe
body = {"schemaVersion": "example/1", "key": signer.fingerprint}
first = seal({**body, "receiptId": "rec_1", "note": "hello"}, None, signer)
second = seal({**body, "receiptId": "rec_2", "note": "again"}, first["receiptHash"], signer)

print(verify([first, second], [signer.public_key()], types=[Example()]).ok)
second["note"] = "edited"
report = verify([first, second], [signer.public_key()], types=[Example()])
print(report.ok, report.broken_at, report.error)
```

It prints:

```text
True
False rec_2 hash mismatch
```

`seal()` adds three link fields to each record:

| Field | What it is |
|---|---|
| `prevReceiptHash` | The previous record's `receiptHash`, or `"genesis"` for the first |
| `receiptHash` | `sha256:` and the SHA-256 of the record's RFC 8785 canonical JSON, without this field and the signature |
| `signature` | `ed25519:` and the Ed25519 signature over the text of `receiptHash` |

You keep the records, and pass the last hash when you seal the next. What a record says is its type's business. `linkhash-provo` defines one type, the payment receipt, and everything about paying.

## What is in it

**Records and chains**

- `seal`, `GENESIS`, `is_hash`, `record_hash`, `check_prev_hash`: linking, hashing and signing a record. `LINK_FIELDS` names the three fields `seal()` adds, and `UNSEALED` the fields added after sealing, such as countersignatures, which stay outside the hash.
- `verify`, `Report`, `RecordType`, `PublicKeys`: checking records you kept, with only public keys. `ChainChecks`, in `linkhash.core.verify`, is the interface of a check over whole chains, passed as `verify(checks=…)`.
  - `verify()` follows each chain from `"genesis"` and reports the first problem: an edit, a forgery, a gap, a fork, or what the record's type says is wrong.
  - It never raises on hostile input.
  - Each key given alone is an identity. An identity whose key was replaced gives its keys as a list, oldest first: `verify(records, [[old, new]], types=…)`.
- `canonicalize`, `sha256_hex_prefixed`: RFC 8785 canonical JSON and its hash. Pass `allow_floats=True` for JSON a counterparty sent.
- `parse_strict`, `parse_record`, `DuplicateKeyError`: JSON read strictly, as UTF-8 with no duplicate keys.
- `rfc3339`, `now_rfc3339`, `parse_rfc3339`, `new_record_id`: the timestamps and ids records use.
- `LinkHashError`: the base of every error the LinkHash libraries define. `linkhash.core.errors` also has `PolicyServiceError` and its subclasses `EngineUnavailable` and `IntegrationError`, for a hosted service that fails a request; each is also a `RuntimeError`.

**Keys and signatures**

- `LocalSigner`, `RecordSigner`, `SignerKind`, `fingerprint_of`, `verify_signature`, `InvalidRecordSignature`: Ed25519 signing. Any object with `kind`, `fingerprint`, `public_key()` and `sign()` is a record signer, so the key can live in a KMS or a signing service.
- `load_public_key`, `public_key_pem`: a public key read from a PEM file or its text, and written as PEM, the form to share it in.
- `KeyedSigner`, `SignerRefused`, `SignerUnavailable`, in `linkhash.core.signers`: the interface for many keys behind one object, as a KMS holds them. It gives keys by name, their public halves (`public_key_of`) and signatures (`sign_with`), never the key itself. `LocalSigner` is both kinds of signer at once.
- `record_signer`, `KeyedRecordSigner`: a record signer over an Ed25519 key a `KeyedSigner` holds by name. `linkhash.core.secp256k1` signs with a secp256k1 key held in this process, with the `linkhash[secp256k1]` extra.
- `linkhash.core.key_lists`: how the keys given to `verify()` are grouped, one identity's keys together, oldest first.
- `sign_statement`, `signed_by`, `statement_hash`, `verify_statement_signature`, `statement_record`, `STATEMENT_RECORD`: a statement several people sign, then sealed into a chain as one record.
- `assertion_text`, `verify_assertion`: a passkey's signature (a WebAuthn assertion) over a text, as one string.

**Anchors and publications**

- `anchor`, `check_anchors`, `AnchorReport`, `prove_inclusion`, `included`: anchors. Each anchor closes a window of a chain under a Merkle root (`linkhash.core.merkle`, RFC 9162). A record removed from a chain's end then shows, and one record can be shown to be in a window.
- `linkhash.core.anchor_witnesses`: checks a vault's countersignature of an anchor.
- `linkhash.core.publications`, `linkhash.core.publication_records`: checking a publication. That covers a chain's proof that its anchor is under a top hash, and the 68 bytes written to a public medium. `check_publications()` checks a run of publication records against a chain's anchors. Making a publication is a publishing service's job, and nothing here writes to a medium or reads one.

**Policy services and vaults**

- `linkhash.core.decision_tokens`: a decision token's form, a compact JWS over Ed25519, for any kind of action.
- `linkhash.core.engine_key_history`, `Issuers`: a policy engine's decision keys, with their history, as the engine publishes them. `linkhash.core.engine_keys` holds one such key over time, and which of its tokens still count.
- `linkhash.core.vault`: `check_countersignature` and `by_one_of` check a vault's countersignature against its identity key. `vault_key_history` reads a vault's keys over time.
- `linkhash.core.services`: the client of LinkHash's policy engine and vault, which aren't open yet, by their address, as the [LinkHash Service Protocol](https://github.com/linkhash-ai/linkhash-python/blob/main/specs/linkhash-service-protocol.md) defines it. [Join the waitlist](https://www.linkhash.ai/#join) and we'll notify you when they're ready. `Instance` is one running copy of an agent: it makes its own key on first use, enrolls once with an operator's token, and signs each request. Its key is in a `KeyFile`, or a store of yours (`InstanceKeys`), such as a KMS. A domain's library makes the instance for you: in payments, `linkhash.provo.policy(url=…)`.
  - `linkhash.core.services.protocol` is the rest of the client, for domain libraries. It carries no stability promise.

## Development

The tests are in the repository only. The package on PyPI, wheel and source archive alike, doesn't carry them. Clone [the repository](https://github.com/linkhash-ai/linkhash-python) to run them:

```bash
cd linkhash-python/packages/linkhash
uv sync
uv run pytest -q
```

## License

MIT. See [LICENSE](https://github.com/linkhash-ai/linkhash-python/blob/main/packages/linkhash/LICENSE).
