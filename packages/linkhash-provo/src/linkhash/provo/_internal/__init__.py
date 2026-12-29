"""The library's own workings, shared by every rail. Nothing here is public: it may change in any release.

- `block`: the `payment()` block, and the decision each rail asks for before signing.
- `paying` and `picking`: `pay()` and `quote()`, and quoting or paying one option.
- `setting_up` and `config`: `setup()`, and the config file it reads.
- `services`: the hosted policy engine, as a policy's decider.
- `vault`: `vault()`, and each payment SDK's signer that has the hosted vault sign.

What is specific to one outside protocol is beside this package: the payment rails in `rails`, and the user's authority
in `mandates`.
"""
