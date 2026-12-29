"""The `provo` command's options, and which command runs."""

import argparse
import sys
from collections.abc import Sequence

from .. import conformance
from ._exit_codes import ran, worst
from ._files import read_lines
from ._help import VERIFY_EXAMPLES, VERIFY_HELP
from ._ledger import ledger_command
from ._mandates import mandates_command
from ._on_chain import on_chain_command
from ._printable import say
from ._publications import publication_options, written_command
from ._verify import verify_command


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("linkhash-provo")
    except PackageNotFoundError:  # run from a source tree that isn't installed
        return "unknown"


def main(argv: Sequence[str] | None = None) -> int:
    """Run the `provo` command line and return its exit code.

    Args:
        argv: The command's arguments, without the program's name; None reads them from `sys.argv`.
    """
    p = argparse.ArgumentParser(
        prog="provo",
        description="Check Provo receipts with only public keys. Reads the files you name; keeps nothing.",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {_version()}")
    sub = p.add_subparsers(dest="command", required=True, metavar="{verify,ledger,pov-conformance}")
    v = sub.add_parser(
        "verify",
        help="check receipts: signatures, links, each rail's rules, and AP2 mandates",
        description=VERIFY_HELP,
        epilog=VERIFY_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    v.add_argument("receipts", metavar="RECEIPTS.jsonl", help="the receipts, one JSON object per line, in any order")
    v.add_argument(
        "--receipt-signer-key",
        metavar="AGENT.pub",
        action="append",
        required=True,
        help="the public key (PEM) of the agent that signed the receipts. Repeat it for each agent. An agent whose "
        "key was replaced: its keys together, oldest first, with commas (OLD.pub,NEW.pub): its chain then carries on "
        "under the new key, and the old one signs nothing after, nor starts a chain: a chain that ends under it "
        "fails, unless --allow-chains-ending-under-replaced-keys. A receipt signed by a key you don't give fails, "
        "and so does a chain signed with two agents' keys",
    )
    v.add_argument(
        "--policy-service-key",
        metavar="ENGINE.pub|JWKS.json",
        action="append",
        default=[],
        help="the public key (PEM) of a policy service whose decisions you trust: a policy engine's decision key; "
        "or a JSON file of the engine's keys as its GET /v1/jwks publishes them, every decision key it has had with "
        "its history: a retired key's decision tokens check only when issued before its retirement and lasting no "
        "longer than 300 s, a leaked key's never. Repeat it for each. A decision a receipt says a policy service "
        "made (enforce or shadow) checks only against these: one issued by any other key, the agent's own among "
        "them, fails, and so does one that names its policy with no token (the agent's word alone), unless the "
        "policy is given in --unsigned-policy",
    )
    v.add_argument(
        "--unsigned-policy",
        metavar="POLICY_ID",
        action="append",
        default=[],
        help="the id of a policy known not to sign its decisions (a policy service's that gives no decision tokens). "
        "With --policy-service-key, its decisions with no token pass, and the output counts the receipts that carry "
        "them as unsigned: the agent's word alone, never taken as the service's. Repeat it for each",
    )
    v.add_argument(
        "--one-chain-per-key",
        action="store_true",
        help="refuse a second chain signed with the same key (one agent, one key, one ledger): then a pass means one "
        "whole history for each key, and a chain left out can't hide behind another. Without it a key may have any "
        "number of chains, one for each instance of an agent",
    )
    v.add_argument(
        "--allow-chains-ending-under-replaced-keys",
        action="store_true",
        help="accept a chain whose newest receipt is signed by a replaced key (one given before a later key in "
        "--receipt-signer-key OLD.pub,NEW.pub). Without it such a chain fails: whoever kept the old key could have "
        "started it after the change. Give it for chains you know ended before the change, such as another "
        "instance's",
    )
    v.add_argument(
        "--anchors",
        metavar="ANCHORS.jsonl",
        help="the anchors kept beside the receipts (provo.anchor()), one JSON object per line: each closes a window of "
        "a chain under a Merkle root, signed with the receipt key and linked to the anchor before it. Given, a receipt "
        "removed from an anchored window is caught, the newest included, and the output says how many receipts no "
        "anchor covers yet. Not with --each",
    )
    v.add_argument(
        "--publications",
        metavar="PUBLICATIONS.jsonl",
        help="one chain's publication records (linkhash-publication/1.0), one JSON object per line, with its anchors "
        "in --anchors: each says a top hash was written to a public medium, and proves the chain's newest anchor is "
        "under it. Given, the records must run on with none missing and every proof must hold, and the output says "
        "how many receipts are published and how many aren't yet. By itself this reads no medium: add --publisher. "
        "For the records since an earlier check, give the top hash recorded then in --continue-from. Not with --each",
    )
    v.add_argument(
        "--publisher",
        metavar="ADDRESS",
        help="the address that writes the publications to their medium (0x…), from somewhere the writer can't "
        "quietly change (it is never taken from the records). With --publications and a --check-on-chain entry for "
        "the records' medium (an EVM chain, eip155:<chain id>: the only kind read), that chain's node is asked "
        "whether each publication was written from this address as its record says, and whether the address "
        "has written any that weren't given",
    )
    v.add_argument(
        "--publications-node",
        metavar="RPC_URL",
        help="a node of the chain the publications were written to, to read them from with --publisher. It reads "
        "the publications only: --check-on-chain also asks about each receipt's own payment. Without it, the "
        "--check-on-chain entry for the records' medium is used",
    )
    v.add_argument(
        "--each",
        action="store_true",
        help="check each receipt on its own: unedited, and signed by a key you gave. For receipts shown apart from "
        "their chains (one receipt, in a dispute). The links between receipts aren't followed, so nothing is said of "
        "what is missing; --continue-from isn't read",
    )
    v.add_argument(
        "--vault-key",
        metavar="HEX_OR_FILE",
        action="append",
        default=[],
        help="the identity key of a vault whose countersignatures you trust (hex, as its GET /v1/identity gives it), "
        "or a JSON file of its key history as the vault's operator publishes it "
        '({"keys": [...]}, every key it has had: a '
        "retired key's countersignatures check only when a policy service's decision token, checked against "
        "--policy-service-key, dates what they answer before its retirement, or before leakedFrom for a key that "
        "leaked: the agent's own word dates nothing, so such a key's countersignature with nothing else to date it, "
        "as on an anchor, isn't counted, and the output says why on an uncounted: line; a revoked key's never "
        "checks). Give each key once. "
        "Repeat it for each. Given, every countersignature on a receipt must be one of theirs, and the output says "
        "how many settled receipts carry the settled one (it is outside the hash, so it can be removed unseen). "
        "With --anchors, every countersignature on an anchor must be theirs too, and the output says how many "
        "receipts the countersigned anchors cover. Without it, countersignatures aren't checked",
    )
    v.add_argument(
        "--continue-from",
        metavar="RECEIPT_HASH",
        action="append",
        default=[],
        help="optional: for a file holding only each chain's newest receipts, the hash of the newest receipt you "
        "checked last time in a chain (sha256:...). verify then checks each window starts exactly at one of "
        "them. Repeat it for each chain; add genesis to allow chains that started since. With --anchors, give "
        "the root of the newest anchor checked then as well; with --publications, the top hash of the newest "
        "publication. Without it, every chain must start at genesis (whole histories)",
    )
    v.add_argument(
        "--mandate-issuer-keys",
        metavar="ISSUERS.jwks",
        action="append",
        default=[],
        help="the public keys of the mandate issuers you trust (the users' banks or agent providers), as a JWKS "
        "file or a single JWK; repeat for several files. Receipts carry their mandates; these keys say which to "
        "believe. A mandate signed by any other key is a finding",
    )
    v.add_argument(
        "--mandates",
        metavar="MANDATES.jsonl",
        help='the AP2 mandates kept beside the receipts (receipt.beside["mandate"], for receipts whose '
        'intent.mandate is null), one JSON object per line: {"receiptId": …, "mandate": the presentation}. '
        "Each is checked as if its receipt carried it, and must be the one its mandateRef names. A receipt with no "
        "mandate inside or given here still verifies: the output says its mandate wasn't checked. With "
        "--mandate-issuer-keys",
    )
    v.add_argument(
        "--check-on-chain",
        metavar="NETWORK=RPC_URL",
        action="append",
        default=[],
        help="ask that network's node whether each settled receipt's transaction happened and moved what the "
        "receipt says (token, payer, payee, amount). EVM (eip155:*, tempo:*): its JSON-RPC URL, e.g. "
        "eip155:84532=https://sepolia.base.org; Solana: its JSON-RPC URL, e.g. "
        "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1=https://api.devnet.solana.com; TON: toncenter's v3 API, e.g. "
        "tvm:-3=https://testnet.toncenter.com/api/v3 (a key in $TONCENTER_API_KEY avoids its rate limit). "
        "With --publications and --publisher, the entry for the records' medium is also where the publications "
        "are read. Repeat for each network; without it, verify stays offline",
    )
    lg = sub.add_parser(
        "ledger",
        help="what was paid: each receipt, then the totals",
        description="List what was paid, from a file of receipts: time, ID, status, amount and to whom, then "
        "the total spent per currency. It doesn't check them: run provo verify first.",
    )
    lg.add_argument("receipts", metavar="RECEIPTS.jsonl", help="the receipts, one JSON object per line")
    lg.add_argument("--last", metavar="7d|24h|90m", help="only receipts this recent")
    lg.add_argument("--json", action="store_true", help="print the receipts as JSON instead")
    pc = sub.add_parser(
        "pov-conformance",
        help="check a rail adapter's mapping against POV's vectors (rail event in, POV outcome out)",
        description="Check a rail adapter's mapping, a function by import path, against POV's reference vectors "
        "(specs/pov-vectors/<rail>.json): each event's outcome must be one POV allows and hold what its vector "
        "expects. Exits 0 when every vector passes, 1 when one fails, 2 when the mapping or a file can't be read.",
    )
    conformance.add_arguments(pc)
    args = p.parse_args(argv)
    if args.command == "pov-conformance":
        return conformance.command(args)
    try:
        lines, line_of = read_lines(args.receipts)
        if args.command == "verify":
            publication_options(args)
            code = verify_command(
                args.receipts,
                args.receipt_signer_key,
                lines,
                line_of,
                args.continue_from,
                args.policy_service_key,
                args.vault_key,
                args.each,
                args.anchors,
                args.one_chain_per_key,
                args.publications,
                args.unsigned_policy,
                args.allow_chains_ending_under_replaced_keys,
            )
            if code != 0:  # receipts that don't verify can't be trusted for anything else
                if args.mandate_issuer_keys or args.check_on_chain:
                    print(
                        "mandates, on-chain: not checked: the receipts don't verify, so what they say can't be trusted"
                    )
                return code
            return worst(
                ran(written_command, args),
                ran(mandates_command, args, lines, line_of),
                ran(on_chain_command, args, lines, line_of),
            )
        return ledger_command(lines, line_of, args.last, args.json)
    except ValueError as e:  # a missing file, a bad key, an unreadable line, a bad --last
        say(str(e), file=sys.stderr)
        return 2
    except ImportError as e:  # a check that couldn't run: the receipts may be fine
        say(f"not checked: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # what nothing above expected, such as a file that isn't receipts given to the ledger
        say(f"provo: stopped on what it couldn't handle ({type(e).__name__}: {str(e)[:200]})", file=sys.stderr)
        return 2
