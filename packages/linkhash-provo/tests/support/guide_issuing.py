"""The guide's Stripe Issuing stand-in: cards with no authorizations until Stripe's test helpers play the merchant.
RailsStub serves it over HTTP (support.guide_stand_ins)."""

import time
import urllib.parse

from support.stripe_issuing import FakeIssuing


class Issuing(FakeIssuing):
    """Stripe Issuing, where cards start with no authorizations and Stripe's test
    helpers play the merchant (create an authorization, capture it)."""

    def __init__(self):
        super().__init__()
        self.script = "none"

    def request(self, method, url, headers, post_data=None, *, _usage=None):
        path = urllib.parse.urlsplit(url).path
        form = {k: v[0] for k, v in urllib.parse.parse_qs(post_data or "").items()}
        if method == "post" and path == "/v1/test_helpers/issuing/authorizations":
            cid, amount = form["card"], int(form["amount"])
            ok = amount <= self.cards[cid]["limit"] and self.cards[cid]["status"] == "active"
            auth = {
                "id": f"iauth_{len(self.auths.get(cid, [])) + 1}_{cid}",
                "object": "issuing.authorization",
                "card": cid,
                "currency": self.cards[cid]["currency"],
                "created": int(time.time()),
                "approved": ok,
                "amount": amount if ok else 0,
                "status": "pending" if ok else "closed",
                "request_history": [] if ok else [{"approved": False, "reason": "spending_controls", "amount": amount}],
                "transactions": [],
                "merchant_data": {
                    "name": form.get("merchant_data[name]", "Data Shop"),
                    "category": "x",
                    "network_id": "M",
                },
            }
            self.auths.setdefault(cid, []).append(auth)
            return self._ok(auth)
        if (
            method == "post"
            and path.startswith("/v1/test_helpers/issuing/authorizations/")
            and path.endswith("/capture")
        ):
            aid = path.split("/")[-2]
            auth = next(a for auths in self.auths.values() for a in auths if a["id"] == aid)
            auth.update(
                status="closed", transactions=[{"id": f"ipi_{aid}", "type": "capture", "amount": -auth["amount"]}]
            )
            return self._ok(auth)
        if method == "post" and path.startswith("/v1/test_helpers/issuing/transactions/") and path.endswith("/refund"):
            tid = path.split("/")[-2]
            auth = next(a for auths in self.auths.values() for a in auths for x in a["transactions"] if x["id"] == tid)
            refund = {
                "id": f"ipi_r{len(auth['transactions'])}_{tid}",
                "type": "refund",
                "amount": int(form["refund_amount"]),
            }
            auth["transactions"].append(refund)
            return self._ok({**refund, "object": "issuing.transaction", "authorization": auth["id"]})
        return super().request(method, url, headers, post_data)
