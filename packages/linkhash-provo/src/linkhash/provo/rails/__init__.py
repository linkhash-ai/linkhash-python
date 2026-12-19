"""The payment rails, one package each.

- `x402` and `mpp` (through pympp) pay per HTTP request.
- `acp` and `ucp` pay checkouts through your httpx client; ucp also over MCP.
- `card` pays with issued cards, one adapter per issuer: `card.stripe` (Stripe Issuing) and `card.lithic`.

Each has `attach()`, `resolve()` and checks for `verify()`. Import the one you use; each imports its own SDK.
"""

__all__: list[str] = []  # a package of modules: import each one
