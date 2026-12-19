"""The guide's ACP merchant stand-in, with a total set per test. RailsStub serves it over HTTP
(support.guide_stand_ins)."""

from support.acp_merchant import Merchant


class Shop(Merchant):
    """The ACP merchant, with a total set per test (minor units)."""

    def __init__(self, total=1):
        super().__init__()
        self.total = total

    def session(self, status=None, order=False, messages=()):
        s = super().session(status, order, messages)
        s["totals"] = [{**t, "amount": self.total} for t in s["totals"]]
        return s

    def __call__(self, request):
        if request.url.path.endswith("/checkout_sessions") and request.method == "POST":
            self.state = "ready_for_payment"  # a new checkout
        return super().__call__(request)
