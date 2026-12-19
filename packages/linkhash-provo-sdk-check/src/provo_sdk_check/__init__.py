"""Check that the payment SDKs you have installed are versions Provo still reads correctly.

Provo turns what an SDK says into receipts: a refusal's wording, an error's class, a field's name, a status, a
reason code. A newer SDK that renames one would make a receipt say the wrong thing, and nothing would fail. This
package reads each installed SDK without calling its functions and reports, per SDK, what is `broken` (something
Provo reads is gone) and what is `new` (values Provo doesn't know and reads as its default).

    from provo_sdk_check import check

    for report in check():
        print(report.sdk, report.installed, "ok" if report.ok else report.broken)

From a shell, run `provo-sdk-check`. `live()` also reads what servers actually send, read-only and with test
credentials only. A value that keeps its name but changes its meaning can't be seen.
"""

from __future__ import annotations

from ._check import SDKS, SPECS, check
from ._live import NotTestCredentials, live
from ._report import Finding, LiveReport, SdkReport

__all__ = ["SDKS", "SPECS", "Finding", "LiveReport", "NotTestCredentials", "SdkReport", "check", "live"]
