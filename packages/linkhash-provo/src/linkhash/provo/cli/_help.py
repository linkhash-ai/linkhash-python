"""The words `provo verify --help` prints above and below its options."""

VERIFY_HELP = """\
Check a file of receipts with public keys only: every hash and signature, the links
between receipts (nothing missing, no forks), each rail's own rules, and, when you give
the issuers' keys, the AP2 mandates the receipts were made under, and, when you give RPC
endpoints, that each settled payment really moved on-chain. With a chain's anchors and
its publication records, it checks what was published where nobody can rewrite it, and,
given the publisher's address and that chain's node, that it was written there. Exits 0
when all of it checks out, 1 when something doesn't, 2 when a check couldn't run (a file
it can't read, a node that didn't answer about a payment).

By default the file holds whole histories: every chain starts at genesis, so a receipt
missing anywhere, the first included, is caught. It may hold any number of chains, from
several agents or from many instances of one agent sharing its name and key (an export of
a database, say). For windows (each chain's receipts since your last check), set
--continue-from to the hash of the newest receipt you checked last time in each chain, once
per chain: each window must start exactly there, and a chain that starts at genesis is
refused, unless you also pass --continue-from genesis (new chains allowed). verify trusts
what you give it (keys, hashes, nodes) and reports exactly what it checked."""


VERIFY_EXAMPLES = """\
examples:
  every chain's whole history:
    provo verify receipts.jsonl --receipt-signer-key agent.pub

  only the receipts since your last check (the file holds just those), in two chains, and
  any chain started since:
    provo verify this-week.jsonl --receipt-signer-key agent.pub \\
        --continue-from sha256:9f2c... --continue-from sha256:41ab... --continue-from genesis

  an agent whose key was replaced (its keys together, oldest first):
    provo verify receipts.jsonl --receipt-signer-key agent-2025.pub,agent-2026.pub

  a file from two agents:
    provo verify receipts.jsonl --receipt-signer-key agent-a.pub --receipt-signer-key agent-b.pub

  and that each settled payment really moved on-chain (asks that network's node):
    provo verify receipts.jsonl --receipt-signer-key agent.pub \\
        --check-on-chain eip155:84532=https://sepolia.base.org

  and the anchors kept beside them (a receipt removed from an anchored window, the last ones included, is caught):
    provo verify receipts.jsonl --receipt-signer-key agent.pub --anchors anchors.jsonl

  and the publications of those anchors (checked against the anchors only: the medium isn't read):
    provo verify receipts.jsonl --receipt-signer-key agent.pub --anchors anchors.jsonl \\
        --publications publications.jsonl

  and that they were written to the medium by the publisher's address, with none withheld (asks its node):
    provo verify receipts.jsonl --receipt-signer-key agent.pub --anchors anchors.jsonl \\
        --publications publications.jsonl --publisher 0x52a1... \\
        --publications-node https://sepolia.base.org

  one receipt, or a few, shown apart from their chains (each checked on its own; says nothing of the rest):
    provo verify one-receipt.jsonl --receipt-signer-key agent.pub --each

  and the vault's countersignatures (its identity key, hex, from its GET /v1/identity):
    provo verify receipts.jsonl --receipt-signer-key agent.pub --vault-key 3b6a27bc…

  receipts a policy engine decided (its decision keys as its GET /v1/jwks publishes them, saved to a file;
  or one key, as PEM):
    provo verify receipts.jsonl --receipt-signer-key agent.pub --policy-service-key engine-jwks.json

  and the users' AP2 mandates (each receipt carries its own; you say which issuers you trust):
    provo verify receipts.jsonl --receipt-signer-key agent.pub --mandate-issuer-keys banks.jwks

  receipts that keep their mandate beside them (intent.mandate null), with the mandates kept:
    provo verify receipts.jsonl --receipt-signer-key agent.pub --mandate-issuer-keys banks.jwks \\
        --mandates mandates.jsonl

Without --mandate-issuer-keys, receipts made under a mandate still verify, and the output
says how many weren't checked against it; so does a receipt whose mandate is beside it and
not given."""
