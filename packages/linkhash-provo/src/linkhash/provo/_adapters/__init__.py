"""Adapters: everything specific to one outside protocol, each in its own module.

- `rails`: the payment rails x402, mpp, acp, ucp and card (one adapter per issuer: card.stripe, card.lithic). Each
  has `attach()`, `resolve()` and its checks for `verify()`.
- `mandates`: the user's authority, on the rails that carry it: ap2 (AP2 mandates, on UCP's AP2 extension).

The rest is shared: `block` holds the `payment()` block and the decision each rail asks for before signing, `paying`
holds `pay()` and `quote()`, `picking` quotes or pays one option, `setting_up` holds `setup()`, `config` reads the
config file, and `vault` is the vault's side of paying.
"""
