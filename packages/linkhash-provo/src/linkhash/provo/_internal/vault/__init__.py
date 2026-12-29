"""The library's side of a hosted vault: `vault()`, which reaches it by its address, and each payment SDK's signer that
has it sign. The HTTP client itself is the core's (`linkhash.core.services`).

Nothing is imported here, so each rail loads only the part it needs."""
