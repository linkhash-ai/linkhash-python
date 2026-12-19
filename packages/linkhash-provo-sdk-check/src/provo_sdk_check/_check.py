"""`check()`, and the SDKs and specs this release of Provo reads, with the versions it is tested with."""

from __future__ import annotations

from types import MappingProxyType

from linkhash.provo.sdk_tables import tested_version

from . import _ap2, _lithic, _mcp, _mpp, _stripe, _ucp, _web3, _x402
from ._read import version
from ._report import Checks, SdkReport

# Each SDK Provo reads: its distribution, the version this release of Provo is tested with (linkhash-provo's own
# pins), and its checks. AP2's SDK is installed from git, so its version is the package's own plus the pinned commit.
# Nothing pins web3 directly: its version is what the SDKs' pins resolve it to in linkhash-provo's lock.
SDKS = MappingProxyType(
    {
        "x402": (_x402.DIST, tested_version("x402"), _x402.check),
        "pympp": (_mpp.DIST, tested_version("pympp"), _mpp.check),
        "stripe": (_stripe.DIST, tested_version("stripe"), _stripe.check),
        "lithic": (_lithic.DIST, tested_version("lithic"), _lithic.check),
        "mcp": (_mcp.DIST, tested_version("mcp"), _mcp.check),
        "ap2": (_ap2.DIST, f"0.1 ({tested_version('ap2')})", _ap2.check),
        "ucp-sdk": (_ucp.DIST, tested_version("ucp-sdk"), _ucp.check),
        "web3": (_web3.DIST, "7.16.0", _web3.check),
    }
)  # read-only: what this release reads
SPECS = MappingProxyType({"ACP": "2026-04-17"})  # ACP has no SDK: Provo reads this spec version's statuses


def check(*sdks: str) -> list[SdkReport]:
    """Check the installed version of each SDK Provo reads.

    Read-only and offline: no SDK's network code runs.

    Args:
        *sdks: The SDKs to check, by name: "x402", "pympp", "stripe", "lithic", "mcp", "ap2", "ucp-sdk" or "web3".
            None given checks every one.

    Returns:
        One `SdkReport` per SDK, in the order checked.

    Raises:
        ValueError: An SDK name isn't one of those.
    """
    unknown = sorted(set(sdks) - set(SDKS))
    if unknown:
        raise ValueError(f"unknown SDK {', '.join(unknown)}: one of {', '.join(SDKS)}")
    reports = []
    for name in sdks or SDKS:
        dist, tested, run = SDKS[name]
        installed = version(dist)
        if installed is None:
            reports.append(SdkReport(sdk=name, installed=None, tested=tested))
            continue
        c = Checks()
        try:
            run(c)
        except Exception as e:  # a change the checks didn't foresee: report it rather than stop
            c.need(False, f"the checks themselves ({type(e).__name__}: {e})", name, "Provo may misread this version")
        reports.append(c.report(name, installed, tested))
    return reports
