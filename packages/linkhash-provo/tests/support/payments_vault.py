"""A stand-in vault that takes only the payment the engine approved: the intent and offer a request carries must be the
ones its token was signed for, as a vault reads who is paid, and how much, from them. The payments' stand-in vaults
extend it by what they sign."""

from service_stand_ins.vault import VaultStandIn

from linkhash.provo.spec.tokens import intent_hash


class PaymentsVault(VaultStandIn):
    def approved(self, body: dict, claims: dict) -> bool:
        return intent_hash(body.get("intent") or {}, body.get("offer")) == claims.get("intentHash")

    def within(self, body: dict) -> bool:
        """A channel's voucher: x402's typed data, or MPP's."""
        return "voucher" in body or (body.get("typedData") or {}).get("primaryType") == "Voucher"
