"""Write the x402 token table in the developer guide (its page holding the table's markers) from the SDK's own
token tables (the ones Provo reads decimals from).

    uv run --group x402 python scripts/x402_token_table.py          # rewrite the table
    uv run --group x402 python scripts/x402_token_table.py --check  # exit 1 if it's stale
"""

import importlib
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
START, END = "<!-- x402-tokens:start -->", "<!-- x402-tokens:end -->"
GUIDE = next(page for page in sorted((REPO / "docs").rglob("*.md")) if START in page.read_text())


def rows():
    import x402

    v1 = {}
    evm = importlib.import_module("x402.mechanisms.evm.default_assets")
    v1.update({f"eip155:{cid}": name for name, cid in evm.V1_NETWORK_CHAIN_IDS.items()})
    svm = importlib.import_module("x402.mechanisms.svm.default_assets")
    v1.update({v2: name for name, v2 in svm.V1_TO_V2_NETWORK_MAP.items()})
    out = []
    for fam in ("evm", "svm", "tvm"):
        table = importlib.import_module(f"x402.mechanisms.{fam}.default_assets").DEFAULT_ASSETS
        for network, assets in table.items():
            for a in assets if isinstance(assets, list) else [assets]:
                out.append((network, v1.get(network, ""), a["symbol"], a["decimals"]))
    return x402.__version__, out


def table() -> str:
    version, rs = rows()
    lines = [
        f"From x402 {version}'s token tables (`packages/linkhash-provo/scripts/x402_token_table.py`; "
        "a test fails when the SDK changes them).",
        "",
        "| Network (CAIP-2) | v1 name | Token | Decimals |",
        "|---|---|---|---|",
    ]
    for network, name, symbol, dec in rs:
        lines.append(f"| `{network}` | {name and f'`{name}`'} | {symbol} | {dec} |")
    return "\n".join(lines)


def main():
    text = GUIDE.read_text()
    head, rest = text.split(START, 1)
    _, tail = rest.split(END, 1)
    new = f"{head}{START}\n{table()}\n{END}{tail}"
    if "--check" in sys.argv:
        if new != text:
            print(
                f"{GUIDE.relative_to(REPO)}'s x402 token table is stale: "
                "run uv run --group x402 python scripts/x402_token_table.py"
            )
            sys.exit(1)
        return
    GUIDE.write_text(new)


if __name__ == "__main__":
    main()
