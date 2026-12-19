# Security policy

## Supported versions

Security fixes go into the latest release of the three packages, which are released together at one version.
Earlier versions are not patched: upgrade to the latest.

## Scope

The three packages in this repository: `linkhash`, `linkhash-provo` and `linkhash-provo-sdk-check`. These
libraries handle signing keys and make signed payment receipts, so reports about how keys are held or used,
how records are signed, hashed, linked or verified, and how limits are enforced are all in scope.

## Reporting a vulnerability

Please do not open a public issue for a security problem.

Report it privately through GitHub: on
[the repository](https://github.com/linkhash-ai/linkhash-python), open the **Security** tab and choose
**Report a vulnerability** ([direct link](https://github.com/linkhash-ai/linkhash-python/security/advisories/new)).
Only the maintainers see the report. We acknowledge it within 3 business days, and keep you updated until a fix
is released.

Say which package and version, what happens, and how to reproduce it. Never include a real private key or a
live credential in a report: a test key shows the problem as well.
