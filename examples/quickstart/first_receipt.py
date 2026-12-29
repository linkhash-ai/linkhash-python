import json
import os
from pathlib import Path

from eth_account import Account
from linkhash import provo
from linkhash.provo import LocalSigner

import seller  # this folder's local seller: it fakes settlement, so no wallet or funds are needed


def owner_only(path, text):  # created 0600: never readable by others, even for a moment
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(text)


# 1. The keys provo.json names, made once and kept: your receipt key (keep agent.seed secret), and a
#    throwaway payer key (the local seller accepts any signed payment).
if not Path("agent.seed").exists():
    owner_only("agent.seed", LocalSigner.generate().seed().hex())
if not Path("payer.key").exists():
    owner_only("payer.key", Account.create().key.hex())

# 2. Every rail provo.json sets up, attached with your receipt key: here, x402 on Base Sepolia. Every
#    setup names its policy; this first run sets no limits yet, so it passes NO_POLICY.
rails = provo.setup("provo.json", policy=provo.NO_POLICY)
pem = provo.public_key_pem(rails.signer.public_key())
Path("agent.pub").write_text(pem)  # share it: whoever checks your receipts needs it

# 3. Your receipts: a file. The newest one's hash links the next receipt to it.
receipts = Path("receipts.jsonl")
saved = receipts.read_text().splitlines() if receipts.exists() else []
last_hash = json.loads(saved[-1])["receiptHash"] if saved else None  # None starts a new chain

# 4. One paid request, one receipt.
url = seller.start()
p = provo.pay(url, idempotency_key=f"quickstart-{len(saved) + 1}", prev_hash=last_hash, rails=rails)

with receipts.open("a") as f:  # every receipt the call made, paid or not
    for r in p.receipts:
        f.write(json.dumps(r.to_dict()) + "\n")
p.raise_for_status()  # PaymentNotSettled: p.receipt.status says failed or unknown, p.receipt.error what to do
assert p.receipt is not None  # its seller asks to be paid, so the payment made one
print(p.response.json()["forecast"])
print(p.receipt.status, p.receipt.receipt_hash)
