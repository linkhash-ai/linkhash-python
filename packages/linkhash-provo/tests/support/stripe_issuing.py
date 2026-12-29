"""An in-memory Stripe Issuing, behind stripe-python's own HTTPClient hook: cards and their
authorizations, as Stripe returns them."""

import json
import time
import urllib.parse

import stripe


class FakeIssuing(stripe.HTTPClient):
    """Cards and their authorizations, as Stripe returns them. Set `script` to
    what the merchant will do with the next card: none | declined:<reason> |
    authorized | captured | reversed."""

    name = "fake"

    def __init__(self):
        super().__init__()
        self.cards, self.by_key, self.auths, self.script = {}, {}, {}, "captured"
        self.at = None  # the second it stamps authorizations with (Stripe's times are whole seconds); None: now's
        self.creates, self.updates, self.writes = 0, [], 0
        self.forms: list[dict] = []  # the fields of each card it was asked to issue or change, as they were sent
        self.disputes = []  # Issuing disputes, each on a capture (an Issuing transaction)

    def own_card(
        self,
        limit_minor: int | None,
        interval="per_authorization",
        status="active",
        currency="usd",
        *,
        controls=None,
        single_use=False,
        expires=(2030, 12),
    ) -> str:
        """A card the agent issued itself (not through Provo); the merchant charges it with charge(). controls: its
        other spending controls (allowed_categories, blocked_merchant_countries, ...); single_use: canceled after
        one payment (lifecycle_controls); expires: its (year, month)."""
        cid = f"ic_own{len(self.cards) + 1}"
        self.cards[cid] = {
            "id": cid,
            "object": "issuing.card",
            "last4": "4444",
            "exp_month": expires[1],
            "exp_year": expires[0],
            "status": status,
            "currency": currency,
            "cardholder": "ich_own",
            "limit": limit_minor,
            "interval": interval,
            "controls": dict(controls or {}),
            "lifecycle_controls": {"cancel_after": {"payment_count": 1}} if single_use else None,
        }
        self.auths[cid] = []
        return cid

    def charge(self, cid: str):
        """The merchant charges the card, as the script says."""
        self.auths[cid] = self.auths[cid] + self._script(cid, self.cards[cid], n=len(self.auths[cid]))

    def request(self, method, url, headers, post_data=None, *, _usage=None) -> tuple[str, int, dict]:
        u = urllib.parse.urlsplit(url)
        q = urllib.parse.parse_qs(u.query)
        form = urllib.parse.parse_qs(post_data or "")
        path = u.path
        if method == "post" and not path.startswith("/v1/test_helpers/"):
            self.writes += 1
            self.forms.append({k: v[0] for k, v in form.items()})
        if method == "post" and path == "/v1/issuing/cards":
            assert headers is not None
            key = headers.get("Idempotency-Key")
            if key in self.by_key:
                return self._ok(self.cards[self.by_key[key]])
            self.creates += 1
            cid = f"ic_{len(self.cards) + 1}"
            card = {
                "id": cid,
                "object": "issuing.card",
                "last4": "4242",
                "exp_month": 12,
                "exp_year": 2030,
                "status": form["status"][0],
                "currency": form["currency"][0],
                "limit": int(form["spending_controls[spending_limits][0][amount]"][0]),
                "interval": form["spending_controls[spending_limits][0][interval]"][0],
                "cardholder": form["cardholder"][0],
                "lifecycle_controls": _lifecycle(form),
            }
            self.cards[cid], self.by_key[key] = card, cid
            self.auths[cid] = self._script(cid, card)
            return self._ok(card)
        if path.startswith("/v1/issuing/cards/"):
            cid = path.rsplit("/", 1)[1]
            if method == "post":
                card = self.cards[cid]
                card["status"] = form["status"][0]
                limit = form.get("spending_controls[spending_limits][0][amount]")
                if limit:  # used again for a purchase: the merchant does what the script says, once more
                    card["limit"] = int(limit[0])
                    card["interval"] = form["spending_controls[spending_limits][0][interval]"][0]
                    self.updates.append((cid, form["spending_controls[spending_limits][0][interval]"][0]))
                    self.auths[cid] = self.auths.get(cid, []) + self._script(cid, card, n=len(self.auths.get(cid, [])))
                return self._ok(card)
            full = dict(self.cards[cid])
            limits = [] if full.get("limit") is None else [{"amount": full["limit"], "interval": full["interval"]}]
            others = full.pop("controls", None) or {}
            full["spending_controls"] = {"spending_limits": limits, "allowed_categories": [], **others}
            expanded = [v for k, vs in q.items() if k.startswith("expand") for v in vs]  # expand[0]=number
            if "number" in expanded:
                full.update(number="4242424242424242", cvc="123")
            return self._ok(full)
        if path == "/v1/issuing/authorizations":
            since = int((q.get("created[gte]") or ["0"])[0])
            data = [a for a in self.auths.get(q["card"][0], []) if a["created"] >= since]
            data.reverse()  # Stripe lists newest first
            return self._ok(_page(data, q, path))
        if path == "/v1/issuing/disputes":
            data = [d for d in self.disputes if d["transaction"] == (q.get("transaction") or [""])[0]]
            return self._ok(_page(data, q, path))
        if path.startswith("/v1/issuing/authorizations/"):
            aid = path.rsplit("/", 1)[1]
            return self._ok(next(a for auths in self.auths.values() for a in auths if a["id"] == aid))
        return json.dumps({"error": {"type": "invalid_request_error", "message": "?"}}), 404, {}

    def _script(self, cid, card, n=0):
        s, now = self.script, self.at or int(time.time())
        suffix = "" if n == 0 else f"_{n + 1}"  # a reused card's later authorizations
        base = {
            "object": "issuing.authorization",
            "card": cid,
            "currency": card["currency"],
            "created": now,
            "merchant_data": {"name": "Example Air", "category": "airlines_air_carriers", "network_id": "MID1"},
        }
        if s == "none":
            return []
        if s.startswith("declined:"):
            return [
                {
                    **base,
                    "id": f"iauth_d{suffix}",
                    "approved": False,
                    "status": "closed",
                    "amount": 0,
                    "request_history": [{"approved": False, "reason": s.split(":", 1)[1], "amount": 118000}],
                    "transactions": [],
                }
            ]
        auth = {
            **base,
            "id": f"iauth_1{suffix}",
            "approved": True,
            "amount": 118000,
            "request_history": [],
            "status": "pending",
            "transactions": [],
        }
        if s == "captured":
            auth.update(status="closed", transactions=[{"id": f"ipi_1{suffix}", "type": "capture", "amount": -117950}])
        if s == "reversed":
            auth.update(status="reversed")
        return [auth]

    def refund(self, auth_id: str, minor: int, n: int = 1):
        """The merchant refunds part of a capture: Stripe lists it on the authorization."""
        auth = next(a for auths in self.auths.values() for a in auths if a["id"] == auth_id)
        auth["transactions"].append({"id": f"ipi_r{n}", "type": "refund", "amount": minor})

    def dispute(self, auth_id: str, status: str, minor: int, n: int = 1):
        """The cardholder disputes the authorization's capture: unsubmitted, submitted, won, lost or expired."""
        auth = next(a for auths in self.auths.values() for a in auths if a["id"] == auth_id)
        capture = next(t for t in auth["transactions"] if t["type"] == "capture")
        self.disputes.append(
            {
                "id": f"idp_{n}",
                "object": "issuing.dispute",
                "transaction": capture["id"],
                "status": status,
                "amount": minor,
            }
        )

    @staticmethod
    def _ok(obj):
        return json.dumps(obj), 200, {"request-id": "req_1"}

    def close(self):
        pass


def _page(data, q, path) -> dict:
    """One page of a list, as Stripe answers: at most 100, from after the object named."""
    if after := q.get("starting_after"):
        data = data[[one["id"] for one in data].index(after[0]) + 1 :]
    size = min(int((q.get("limit") or ["10"])[0]), 100)
    return {"object": "list", "data": data[:size], "has_more": len(data) > size, "url": path}


def _lifecycle(form) -> dict | None:
    """A new card's lifecycle_controls, as Stripe keeps them: canceled after this many payments."""
    payments = form.get("lifecycle_controls[cancel_after][payment_count]")
    return {"cancel_after": {"payment_count": int(payments[0])}} if payments else None
