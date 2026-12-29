# In production

What changes when the agent goes to production: where its keys live, and how many instances of one agent share its chain, its budget and its cards.

## Your keys, and where they should live

Provo signs receipts with your receipt key. Your payment keys sign the x402 and MPP payments: `setup()` reads each one your config names, holds it in the agent's process, and signs for the rail's SDK with it. In this guide's examples, each sits in a file or an environment variable; in production, none should be a file on the agent's host:

| Key | Signs | In the examples | In production | What it protects |
|---|---|---|---|---|
| The receipt key (Provo's `signer=`) | every receipt, and a local policy's decision tokens | `LocalSigner(seed)`: a 32-byte seed in a `0600` file, or an environment variable | a remote signer, behind Provo's signer interface (below): a KMS, an HSM or a signing service that signs Ed25519, so the key can't be copied off the agent's host | who wrote the receipts: a stolen key forges receipts that verify. A remote signer stops the theft, but while the agent's host is compromised, it can still be asked to sign |
| The payment keys (x402, MPP) | each transfer | a key file or a variable that `setup()` reads (`payer_key`) | a signer of yours, such as a KMS's, named in the config (`{"signer": "<ref>"}`, below). Once LinkHash's hosted services open, a vault, `vault(url=…)`: the agent holds no payment key, and the vault signs only what the policy engine approved. Its signers go to `setup()` in place of the key: `x402_signers=` (x402), `mpp_methods=` (MPP) | the money |
| The instance key (`policy(url=…)`'s `instance_key`) | each request to the policy engine and the vault, as this running copy of the agent | a file the library makes and keeps (`instance_key`) | a store of yours where your other keys are (a KMS): a `linkhash.core.services.InstanceKeys`, given in code as `policy(url=…, instance_key=your_store, …)`, so the key never leaves it; or else a file only the agent can read, one for each running copy | who asks for a decision or a signature: a stolen key asks as this agent until it is replaced |
| The API keys (Stripe, Lithic, a PSP) | each rail's API calls | a test key, in a file the config names | a restricted key with only what Provo's rails need (Stripe: read access to Issuing for the card rail, and issuing shared payment tokens if your checkouts pay with the config's tokens), in a secret manager, rotated | the accounts behind them |

**One signer interface for every key.** Every key sits behind one interface, `linkhash.core.signers`. Whatever signs asks the key's holder for the public half and for signatures, never for the key itself.

- The library's `LocalSigner` holds keys in this process's memory. These are the config's own keys: the receipt key, the payer keys and TON Center's key.
- A KMS adapter of yours, behind the same interface, holds them in your KMS.
- To sign through a holder of your own, name the key in the config as `{"signer": "<ref>"}`, and give `setup(keyed_signer=…)` the signer that holds it. That rail then signs through it. For example, `"receipt_signing_key": {"signer": "agent-receipts"}` or `"payer_key": {"signer": "base-wallet"}`.

A remote signer isn't a vault. It keeps the key off the agent's host, but it signs whatever the agent asks. A vault checks each payment before it signs it.

**A vault: `vault()`.** The vault is one of LinkHash's hosted services, which [aren't open yet](services.md). [Join the waitlist](https://www.linkhash.ai/#join) and we'll notify you when they're ready. Until then your agent signs with its own keys, your own policy decides each payment, and you leave out `setup()`'s `vault=`. The vault authorizes payments beside the policy engine that decides them: it signs, or lets through, only a payment the engine approved. So its policy is always the engine's, `policy(url=…)`, and a vault given a policy of your own is refused when it is made.

The vault countersigns either way: each payment it checks, before it is sent, and again once settled, on the rails whose settlement it can countersign. What you choose is who signs it, by which of two parameters you give the vault's address in. One vault can do both, so the address may be the same:

- **`vault(url=…, policy=…, instrument=…)`: the vault signs for the agent.** Each chain's wallet, the card issuer's API key and Stripe's stay in the vault, away from the agent. `instrument` is what pays, as the policy engine names it. It is a name, not a key: which key it is, only the vault knows.
- **`vault(countersign_url=…, policy=…)`: the agent signs for itself.** The agent signs its x402 payments and its MPP payments on Tempo with the keys in its config. The vault checks each one before it is sent, and countersigns it once settled. Cards, Stripe tokens and MPP's EVM and Stripe methods aren't paid this way: beside any vault, they go through `vault(url=…)` only, and `setup()` refuses the config's own card issuer key and Stripe key.

`keys.signs_for_agent` says which of the two a vault is.

A vault that signs for the agent gives the rails what they would otherwise make from your keys:

| Call | Where it goes |
|---|---|
| `x402_signers(networks)` | `setup(x402_signers=…)`, on EVM, Solana and TON |
| `card_issuer(instrument)` | the card rail's issuer. It mints a card for each purchase |
| `stripe_tokens(instrument)` | the checkout rails' `issue_shared_payment_token(key=…)`, in place of your Stripe key |
| `tempo_account()` | pympp's Tempo account: `tempo.charge(account=keys.tempo_account(), …)` |
| `mpp_evm_account()`, `mpp_stripe_token("pm_…")` | MPP's EVM and Stripe methods. Beside a vault, MPP's methods pay only through it |

A vault given `countersign_url` has none of these: the agent's own keys pay. Each raises `ValueError`, saying so.

More about vaults:

- **Payment channels.** x402's batch settlement and an MPP session go through the vault too. Each deposit is decided before the vault signs it. With `countersign_url`, the agent signs each deposit first, and it is decided before the vault checks it. After a restart, a channel left open may need the vault's `remember_channel()` ([Payment channels](channels.md) says when).
- **Cards.** A card the vault mints is for one purchase. An instrument that is one predefined card is used for each purchase, with `cards.use()`: the vault opens it for the approved amount. If its charges can't be read then, `use()` closes it again and raises.
- **Every x402 and MPP payment is checked before it is sent.** With `setup(vault=…)`, the vault sees each one before it is sent, whoever signed it. If you attach your own x402 client to pay from a wallet the remote vault holds, give `attach()` the same `vault=`, which payment channels need. A payment it won't countersign isn't sent, and the receipt is `failed` and says why. When the vault doesn't sign an x402 payment, because it refuses or can't be reached, the receipt says only that no payment was created. A checkout paid with a credential step of your own doesn't go through the vault.

**The vault's word, on the receipt.** A vault countersigns a payment twice:

1. **The decision.** It countersigns the intent and the verdict, on the receipt's decision, as `vaultCountersignature`.
2. **The settled payment.** Once the payment settled, it countersigns the payment as it landed. This goes in the receipt's `countersignatures`. They are kept outside the receipt's hash, so the receipt verifies with or without them.

What can stand in place of the settled countersignature, in the receipt's `countersignatures`:

- **A mismatch.** The rail shows the payment differently, or the receipt isn't signed with a key the approval allows: a `vault.settled` mark with `mismatch`, the vault's reason. The vault's answer is final: the library logs a warning once, and doesn't ask again.
- **Unsupported.** A rail whose settlement the vault doesn't countersign, such as an MPP payment through Stripe: a mark with `unsupported` and the vault's reason. It says nothing either way, and isn't asked again.
- **Nothing yet.** A vault that can't tell yet, or can't be reached, adds nothing. To ask again, pass `setup(vault=…)`: `resolve()` then asks for each receipt it finds settled. Or call `keys.countersign(receipt)` yourself.

**Checking countersignatures.** Anyone can check them, with the open library alone and the vault's identity key, which the vault gives to anyone who asks:

- A whole chain: `verify(…, vaults=[vault_key])`, or `provo verify --vault-key` from the command line.
- One countersignature: `linkhash.core.vault.check_countersignature(c, vault_key, receipt_hash=…)`.

**A vault's key can be replaced.** Give `vaults=` the vault's key history, as the vault's operator publishes it (`{"keys": [...]}`). What an old key countersigned still checks when something else dates it before the key was retired:

- What can date it is a policy service's decision token, checked against the engine's keys (`policy_service_keys=`). It has to date the countersignature before the key's retirement, or, for a key that leaked, before its `leakedFrom` if that is earlier.
- What can't date it: the countersignature's own time, or anything the agent's own key signed, such as a local decision's token or an anchor.
- So an old key's countersignature of an anchor, or of a receipt with only local decisions, is no longer counted. The chain still verifies. `Report.uncounted` lists each such countersignature with the reason, and `provo verify` prints an `uncounted:` line for each.

**From asyncio.** `setup()` makes the sync clients once. The async clients, x402's httpx client, MPP's, the checkouts' and MCP's, are made for each call, in that call's event loop.

For an x402 or MPP charge, `apay()` awaits the policy engine and the vault. The payment doesn't hold its event loop while either answers, except an MPP payment a vault signs or checks: the SDK signs on the loop, so it waits there for the vault. MPP's Stripe method asks the vault on a thread.

- A UCP or ACP checkout through an async client awaits the policy engine too: at its requests, its quote, its `issue_shared_payment_token` step and the user's mandates. Use `await ucp.amandates()` in place of `ucp.mandates()`.
- A vault issues a checkout's Stripe token on a thread. The token never lasts past the engine's approval, rounded up to a whole minute.

Two things are sync by their nature:

- **A card.** Pay it from asyncio with `await asyncio.to_thread(provo.pay, …)`.
- **An MPP session's deposit signed or checked by a vault.** What the deposit moves is known only inside the SDK's signer, a plain function that pympp calls on the loop. So the policy and the vault are asked there, and several payments on one loop wait for them together. x402's SDK signs on a thread, so its batch settlement deposits don't hold the loop.

Each pairing of a policy and the keys says plainly what it protects:

| The policy | The payment keys | What it protects |
|---|---|---|
| local | the agent's, no vault | honest mistakes, in what goes through Provo. Not a compromised agent, which holds the keys and the policy |
| `policy(url=…)` | the agent's, no vault | the engine decides every payment made through Provo; the key on the agent's host can still pay without it |
| `policy(url=…)` | the agent's, `vault(countersign_url=…)` | as above, and the vault checks each payment before it is sent and countersigns it once settled |
| `policy(url=…)` | `vault(url=…)` | no payment key on the agent's host: nothing is paid that the engine didn't approve |
| local | either vault | refused when it is made: a vault signs only what the policy engine approved. Give the policy the engine's URL |

**Only money at a key the vault holds is protected by the vault.** The vault signs only approved payments from its own keys, so code that goes around the library can't move that money.

An agent that keeps its own key, with `countersign_url=`, works differently:

- The library asks the vault about each payment before it sends it, and sends it only once the vault has countersigned it.
- `pay_when_unreachable=True` pays while that vault can't be reached, with a warning each time, and the decision is marked.
- Code that skips the library can still spend that key's money, and its receipts then carry no countersignature from the vault. Fund such a key only with what you would accept losing that way.

**A card is an instrument too.** A card's number pays anyone who holds it. Lock each card to its vendor, as tightly as your issuer allows, before Provo pays with it. See [Lock each card to its vendor](rails/cards.md#lock-each-card-to-its-vendor).

**A remote receipt signer.** Provo calls `signer.sign(bytes)` for each receipt, and anything with `kind`, `fingerprint`, `public_key()` and `sign(bytes)` will do: `fingerprint_of(public_key)` gives the fingerprint. Here a signing service holds the key:

<!-- example:remote-signer -->
```python
import httpx

from linkhash import provo
from linkhash.provo import fingerprint_of, load_public_key, verify

SIGNING_SERVICE = "https://signer.example"  # a signing service, or your KMS's API: it holds the receipt key


class RemoteSigner:
    """Provo's receipt signer, with the key elsewhere: Provo asks it to sign each receipt's hash."""

    kind = "remote"

    def __init__(self, url):
        self.url = url
        self._public = load_public_key(httpx.get(f"{url}/public-key").content)
        self.fingerprint = fingerprint_of(self._public)

    def public_key(self):
        return self._public

    def sign(self, data: bytes) -> bytes:
        r = httpx.post(f"{self.url}/sign", content=data)
        r.raise_for_status()
        return r.content


config = {
    "agent": {"name": "briefing-agent"},  # no receipt_signing_key: signer= takes its place
    "x402": {"networks": [{"network": "eip155:84532", "payer_key": {"env": "EVM_PRIVATE_KEY"}}]},
}
rails = provo.setup(config, signer=RemoteSigner(SIGNING_SERVICE), policy=provo.NO_POLICY)
p = provo.pay("https://api.example.com/data", rails=rails, idempotency_key="brief-remote-1", prev_hash=None)
print(p.receipt.status, verify([p.receipt.to_dict()], [rails.signer.public_key()]).ok)
```
<!-- /example:remote-signer -->

It prints:

```text
settled True
```

- **It's called once for each receipt, and once for each decision token** a local policy's allow carries (the receipt key signs both), so a remote signer adds its round trips to each payment. Sign from the agent's region, and give the call a timeout.
- **From asyncio, give it `async def asign(self, data: bytes) -> bytes`** as well: `apay()` awaits it for each receipt, so the event loop goes on while the signing service answers. Without one, `apay()` calls `sign()` on a thread. A local policy's decision token is still signed with `sign()`, on the loop: with a remote signer, that holds the loop once for each allowed payment.
- **Keep the public key with your receipts' readers:** `verify` needs it, and a signer you rotate means a new key for the receipts after it, in the same chain: give `verify` every key you've used, as one list, oldest first (`[[old, new]]`).

## Many instances, processes and machines

In production, one agent often runs as many instances (processes, containers, machines), all under its one name, and maybe its one key. Provo keeps no state, so it can't make them take turns: it links each receipt to the `prev_hash` you give when the payment begins, and two payments that begin on the same head fork the chain. Three ways keep it whole:

| | How | What it costs |
|---|---|---|
| **One payment at a time per chain** | A lock around each `payment()` block: a `threading.Lock` or `asyncio.Lock` in one process; for processes on one machine, a lock on a file of its own (not the receipts file: a lock on it is lost when the file is replaced or moved); the database's lock across machines | Payments on that chain wait for each other |
| **A chain per instance** | Each instance starts its own chain (`prev_hash=None`) and keeps its own head. `verify` checks them all together, from an export of every instance's receipts: it tells chains apart by their links, never by name | Nothing to coordinate. Under a budget, give each instance its own: a policy each, and on UCP's AP2 a mandate each (below) |
| **One chain, payments at once** | Link each receipt when you save it, under your store's lock: if another receipt was saved since this payment began, seal it again onto the newest with `provo.seal` (the same receipt, with a new link and signature). Or give `pay(store=…)` a `ReceiptStore` of yours, and Provo does it (below) | A short lock around each save, none around the payment |

The third, in one process, with three payments at once (`threading.Lock` stands in for your store's lock):

<!-- example:at-once -->
```python
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor

from eth_account import Account
from x402 import x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo import GENESIS, NO_POLICY, LocalSigner, seal, verify
from linkhash.provo.rails.x402 import attach, payment

RECEIPTS = "receipts-at-once.jsonl"
store_lock = threading.Lock()                         # your store's lock: a lock file across processes, the database's across machines

def newest():
    try:
        with open(RECEIPTS) as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return None
    return json.loads(lines[-1])["receiptHash"] if lines else None

def save_linked(receipt, signer):
    """Save a receipt as the newest. One whose payment began before another was saved is sealed again onto it."""
    with store_lock:
        r, head = receipt.to_dict(), newest()
        if r["prevReceiptHash"] != (head or GENESIS):
            r = seal(r, head, signer)                 # the same receipt: a new link and signature
        with open(RECEIPTS, "a") as f:
            f.write(json.dumps(r) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return r

def pay(key):
    p = None
    try:
        with payment(agent_name="briefing-agent", idempotency_key=key, prev_hash=newest()) as p:
            return session.get("https://api.example.com/data")
    finally:
        if p is not None and p.receipt is not None:
            save_linked(p.receipt, signer)

signer = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))
client = x402ClientSync()
register_exact_evm_client(client, EthAccountSigner(Account.from_key(os.environ["EVM_PRIVATE_KEY"])))
session = attach(signer, client, policy=NO_POLICY)

with ThreadPoolExecutor(3) as pool:                   # three payments at once, each in its own block
    list(pool.map(pay, ["brief-a", "brief-b", "brief-c"]))

with open(RECEIPTS) as f:
    report = verify(f.read().splitlines(), [signer.public_key()])
print(report.ok, report.chains, report.count)        # True 1 3: one chain, no fork
```
<!-- /example:at-once -->

**`pay(store=…)` does this for you.** Give `pay()` or `apay()` a `ReceiptStore` in place of `prev_hash`. Give one of the two. Giving both raises `ValueError`, and giving neither raises `TypeError`. A store also needs rails from `provo.setup()`, or it raises `ValueError`.

A `ReceiptStore` is any object with these methods:

- `newest()`: the chain's newest `receiptHash`, or `None`.
- `append(link)`: called one at a time, under the store's own lock. Keep `link(newest)` as the next receipt, and return it.
- `signed(receipt)`: the receipt, now signed.
- `countersigned(receipt)`: the receipt, now countersigned by the vault.
- `beside(receipt_id, values)`, optional: what `setup(personal=…)` kept beside the receipt, outside its hash (`receipt.beside`). That is a salted purpose and its salt, or a user's AP2 mandate. It is given once the receipt is kept, so you can keep it apart from the receipts and erase it later. A store without it is never asked. A failure in it is logged, and leaves the kept receipt as it is.

What Provo does with it:

1. It links each receipt onto the store's newest as it's kept.
2. It signs the receipt after the lock is let go. A receipt kept without a `signature` is kept out of sight until `signed()` gives it signed.
3. Only then does it ask the vault to countersign it.

For `apay()`, each method may have an awaited twin: `anewest`, `aappend`, `asigned`, `acountersigned`, `abeside`. A method without one is called on a thread. A store that couldn't keep a receipt raises `ReceiptNotKept`, with the payment on `e.payment`. The payment stands.

With a database, the store's lock is the database's. A unique key on the previous receipt's hash means only one receipt can ever follow another, so the chain can't fork: read the newest receipt, seal onto it if it moved, insert, and if another instance got there first (a unique violation), seal again onto the new newest and retry. No lock is held across a payment.

```sql
CREATE TABLE receipts (
  chain     text      NOT NULL,       -- the chain the instances share
  seq       bigserial PRIMARY KEY,    -- the order receipts were stored in
  prev_hash text      NOT NULL,
  hash      text      NOT NULL UNIQUE,
  receipt   jsonb     NOT NULL,       -- exactly as to_dict() returns it
  UNIQUE (chain, prev_hash)           -- one receipt follows each receipt: no fork
);
```

What else instances share:
- **A budget:** a policy's holds, and a `mandate()`'s, cover only the payments running in its own process. Each counts only the receipts it was given when it was made, so instances that share one budget can overspend it between their saves.
  - Give each instance a budget of its own, or send the budgeted payments through one instance. See [What a local policy can't guarantee](limits.md#what-a-local-policy-cant-guarantee), and for a mandate, [What to check, and what Provo can't](mandates.md#what-to-check-and-what-provo-cant). `check_chain` catches a mandate's spending past it afterward.
- **A card:** two instances paying with one card can't be told apart. Give each instance its own card (or each purchase), and resolve a pending purchase before its card pays again ([Cards](rails/cards.md)). `CardChecks` catches a charge counted twice.
- **Resolving:** resolve each open receipt from one instance, the one whose chain holds it. `verify` flags a receipt resolved twice.
- **The receipt key:** one key may sign every instance's chains, as long as each instance keeps its own head with its receipts.

## Connections to sellers

Each call's async clients, x402's and MPP's, are made for that call and closed after it. So by default each call to a seller opens a new connection, and over https a new TLS handshake.

A server that pays for many agents, or makes rails for each payment, can keep connections open between calls. Give `provo.setup(config, connections=…)` a `SellerConnections`: an object with `lent()`, which returns an `httpx.AsyncBaseTransport` for one client.

- **`lent()` is called on the event loop the call pays on**, once for each client the call makes, and the transport is used from that loop only.
- **The client closes what it was lent** when the call ends, so a transport lent from a pool you share between calls must leave the pool open when it's closed.
- **The library keeps no pool.** What keeps the connections is yours: one pool for every agent's rails, say, or one per event loop.
