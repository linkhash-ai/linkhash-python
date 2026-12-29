"""A stand-in vault for MPP: it signs a Tempo transaction whole, a session's vouchers and their closing, an MPP EVM
payment (as x402's), and issues a Stripe token. It checks what it signed, and a Tempo payment signed with the key of an
agent that keeps its own (own: that key's address)."""

import attrs
from eth_account import Account
from mpp.methods.tempo import TempoAccount
from mpp.methods.tempo.session import _voucher as vouchers
from mpp.methods.tempo.session._chain import parse_credential_transaction, parse_open_call
from mpp.methods.tempo.session._channel import compute_channel_id, expiring_nonce_hash
from mpp.methods.tempo.session._protocol import ESCROW_ADDRESS, ChannelDescriptor
from pytempo import TempoTransaction

from support.vault_stand_in import WALLET_KEY, StandInVault


class MppVault(StandInVault):
    def sign_for(self, body: dict) -> tuple[dict, str]:
        if body["kind"] == "stripe-spt":
            return {"token": "spt_1"}, _token_digest(body)
        if body["kind"] != "tempo":
            return super().sign_for(body)
        if "voucher" in body:
            digest = _voucher_digest(body["voucher"])
            signed = TempoAccount.from_key(WALLET_KEY).sign_hash(bytes.fromhex(digest))
            return {"signature": "0x" + _canonical(signed).hex(), "address": self.wallet.address}, digest
        unsigned = _unsigned(TempoTransaction.decode(body["transaction"]))
        signature = unsigned.sign(WALLET_KEY).sender_signature.to_bytes()
        answer = {"signature": "0x" + signature.hex(), "address": self.wallet.address}
        channel = _opened(body["transaction"], self.wallet.address)
        return {**answer, **({"channelId": channel} if channel else {})}, unsigned.get_signing_hash().hex()

    def signed_here(self, body: dict) -> str | None:
        if body["kind"] == "stripe-spt":
            return _token_digest(body) if body["reference"] == "spt_1" else None
        if body["kind"] != "tempo":
            return super().signed_here(body)
        if "voucher" in body:
            digest = _voucher_digest(body["voucher"])
            by = Account._recover_hash(bytes.fromhex(digest), signature=body["signature"])
        else:
            tx = TempoTransaction.decode(body["transaction"])
            digest, by = _unsigned(tx).get_signing_hash().hex(), tx.recover_sender()
        return digest if by == self.wallet.address or by in self.own else None


def _token_digest(body: dict) -> str:
    return repr(sorted(body["fields"].items())).encode().hex()


def _unsigned(tx: TempoTransaction) -> TempoTransaction:
    return attrs.evolve(tx, sender_signature=None, sender_address=None)


def _canonical(signature: bytes) -> bytes:
    """With the recovery id a voucher's signature ends with: 27 or 28."""
    return signature[:64] + bytes([signature[64] + 27 if signature[64] < 27 else signature[64]])


def _voucher_digest(voucher: dict) -> str:
    digest = vouchers.close_authorization_digest if voucher.get("close") else vouchers.voucher_digest
    made = digest(
        channel_id=voucher["channelId"],
        cumulative_amount=int(voucher["cumulativeAmount"]),
        chain_id=voucher["chainId"],
        escrow=voucher.get("escrow") or ESCROW_ADDRESS,
    )
    return made.removeprefix("0x")


def _opened(raw: str, payer: str) -> str | None:
    """The channel a transaction opens, as the escrow names it; None for one that opens none."""
    try:
        parsed = parse_credential_transaction(raw, escrow_contract=ESCROW_ADDRESS, label="open")
        call = parse_open_call("0x" + parsed.management_call[2].hex())
    except Exception:
        return None
    descriptor = ChannelDescriptor(
        payer=payer,
        payee=call.payee,
        operator=call.operator,
        token=call.token,
        salt=call.salt,
        authorized_signer=call.authorized_signer,
        expiring_nonce_hash=expiring_nonce_hash(raw, payer),
    )
    return compute_channel_id(descriptor, chain_id=TempoTransaction.decode(raw).chain_id)
