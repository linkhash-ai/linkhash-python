# Contributing

## Issues and pull requests

- **Found a problem, or want something?** Open an [issue](https://github.com/linkhash-ai/linkhash-python/issues). Give the package and version, what you ran, and what happened.
- **A security problem** is reported privately. See [SECURITY.md](SECURITY.md).
- **Sending a change?** Open a pull request against `develop`, the default branch. `main` holds released code only. A change comes with tests that fail without it.
- **Adding a payment rail, or a card issuer?** Open an issue first. [docs/adding-a-rail.md](docs/adding-a-rail.md) lists what a rail is made of, the tests it is merged with, and the documents that change with it.

By contributing, you agree that your contribution is licensed under the repository's [MIT license](LICENSE).

## Checks

Run the checks from the repository's root before you push. You need Python 3.12 or later and [uv](https://docs.astral.sh/uv/).

- `scripts/check.sh` runs the checks CI runs on one system and one Python: lint and format, the workflows, secrets, types, known vulnerabilities in the dependencies, the tests and the quickstart.
- `scripts/check.sh --fast` runs lint, format, the workflows, secrets and types: all but the vulnerability scan, the tests and the quickstart, in under a minute.
- The pre-commit hook runs lint, format and the secrets check on what you commit. Install it once:

  ```bash
  uvx pre-commit install
  ```

## Tests

Each package is tested from its own folder, with its own locked dependencies (`--locked` refuses a lock file that is out of date, as CI does):

```bash
(cd packages/linkhash && uv run --locked pytest -q)
(cd packages/linkhash-provo && uv run --locked --group x402 --group rails --group ap2 pytest -q)
(cd packages/linkhash-provo-sdk-check && uv run --locked pytest -q)
uv run --locked --project packages/linkhash-provo pytest -q tests
```

The last line runs the repository's own tests, which check what the packages share, such as the rules below. [docs/contributing.md](docs/contributing.md) says what each group of tests needs, how the guide's examples are tested, and how to run the live tests on testnets.

## Layout rules

- **`linkhash` is an implicit namespace package.** No distribution may ship `src/linkhash/__init__.py`, or it would hide every other package's modules. `tests/test_namespace.py` enforces this.
- **The three packages are released together, at one version.** `linkhash-provo` pins `linkhash` to exactly that version, and `linkhash-provo-sdk-check` pins `linkhash-provo` the same way.
- **One tag for each release:** `v` and the version, such as `v0.1.0`. [docs/contributing.md](docs/contributing.md#releasing) has the steps.
- **Every product ships as its own PyPI distribution.** `linkhash` and `linkhash-provo` share the `linkhash.*` import namespace.
- **Products depend on `linkhash` (core), never on each other's internals.**

The folders are listed in [docs/contributing.md](docs/contributing.md#repository-layout).
