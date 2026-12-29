"""What `provo verify` exits with, and which code wins when its checks end differently."""

import sys
from collections.abc import Callable

from ._printable import say

BROKEN = 1  # something doesn't check out
UNCHECKED = 2  # a check couldn't run


def ran(check: Callable[..., int], *given: object) -> int:
    """Return what a check found, or UNCHECKED, saying why, when it couldn't run: a file, a key or an option it can't
    read, or a package that isn't installed. The other checks still run, and what they find still counts."""
    try:
        return check(*given)
    except ValueError as e:
        say(str(e), file=sys.stderr)
    except ImportError as e:
        say(f"not checked: {e}", file=sys.stderr)
    except Exception as e:  # what the check didn't expect
        say(f"provo: stopped on what it couldn't handle ({type(e).__name__}: {str(e)[:200]})", file=sys.stderr)
    return UNCHECKED


def worst(*codes: int) -> int:
    """Return the code for several checks: BROKEN when any found something wrong, else UNCHECKED when any couldn't
    run, else 0."""
    return BROKEN if BROKEN in codes else max(codes, default=0)
