"""The `provo` command: check receipts with only public keys. It reads the file you name and keeps nothing.

    provo verify receipts.jsonl --receipt-signer-key agent.pub     # hashes, signatures, links, rails' rules
    provo verify receipts.jsonl --receipt-signer-key agent.pub --mandate-issuer-keys banks.jwks
                                                                   # ... and the AP2 mandates they carry
    provo ledger receipts.jsonl [--last 7d] [--json]               # what was paid
    provo pov-conformance my.adapter:to_pov vectors.json           # a rail adapter against the outcome vectors

`provo verify --help` explains every option, with examples.
"""

from ._main import main
from ._report import print_report

__all__ = ["main", "print_report"]
