"""An in-memory ReceiptStore for tests (pay(store=…)): a chain kept in a list, one append at a time. moves: how
many other receipts get onto the chain first, before the payment's receipt is kept (as other payments of the same chain
would), so that it must be linked again. What it saw: appended (each receipt as kept, unsigned when it was linked
again), signed_seen (each it was given again, signed) and countersigned_seen (with countersignatures)."""

import threading

OTHER = "sha256:{:064x}"  # the hash another payment's receipt is kept under, by its place in the chain


class MemoryStore:
    def __init__(self, newest: str | None = None, moves: int = 0):
        self.chain: list[dict] = [{"receiptHash": newest}] if newest else []
        self.moves, self.appended, self.signed_seen, self.countersigned_seen = moves, [], [], []
        self._one_at_a_time = threading.Lock()

    def newest(self) -> str | None:
        return self.chain[-1]["receiptHash"] if self.chain else None

    def append(self, link) -> dict:
        with self._one_at_a_time:
            while self.moves:  # other payments' receipts kept first: the chain moved under this one
                self.moves -= 1
                self.chain.append({"receiptHash": OTHER.format(len(self.chain) + 1)})
            receipt = link(self.newest())
            self.chain.append(receipt)
            self.appended.append(receipt)
            return receipt

    def signed(self, receipt: dict) -> None:
        self.signed_seen.append(receipt)
        self._replace(receipt)

    def countersigned(self, receipt: dict) -> None:
        self.countersigned_seen.append(receipt)
        self._replace(receipt)

    def _replace(self, receipt: dict) -> None:
        at = next(i for i, r in enumerate(self.chain) if r.get("receiptId") == receipt["receiptId"])
        self.chain[at] = receipt

    def kept(self) -> list[dict]:
        return [r for r in self.chain if "receiptId" in r]


class AwaitedStore(MemoryStore):
    """The same chain, kept by a store that says how it is awaited (anewest, aappend, asigned, acountersigned): what
    apay() uses on its event loop. Called any other way from a running loop's thread, it says so (it would hold the
    loop), so a test fails loudly."""

    _awaited = False  # inside one of its awaited methods

    def _not_on_a_loop(self) -> None:
        import asyncio

        if self._awaited:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        raise AssertionError("the store was called on the event loop's thread: it would hold the loop")

    def newest(self) -> str | None:
        self._not_on_a_loop()
        return super().newest()

    def append(self, link) -> dict:
        self._not_on_a_loop()
        return super().append(link)

    def signed(self, receipt: dict) -> None:
        self._not_on_a_loop()
        super().signed(receipt)

    def countersigned(self, receipt: dict) -> None:
        self._not_on_a_loop()
        super().countersigned(receipt)

    def _as_awaited(self, method, *given):
        self._awaited = True
        try:
            return method(self, *given)
        finally:
            self._awaited = False

    async def anewest(self) -> str | None:
        return self._as_awaited(MemoryStore.newest)

    async def aappend(self, link) -> dict:
        return self._as_awaited(MemoryStore.append, link)

    async def asigned(self, receipt: dict) -> None:
        self._as_awaited(MemoryStore.signed, receipt)

    async def acountersigned(self, receipt: dict) -> None:
        self._as_awaited(MemoryStore.countersigned, receipt)


class BesideStore(MemoryStore):
    """The same chain, kept by a store that also keeps what is beside each receipt (beside(), optional): beside_seen,
    each (receiptId, values) it was given, in order."""

    def __init__(self, newest: str | None = None, moves: int = 0):
        super().__init__(newest, moves)
        self.beside_seen: list[tuple[str, dict]] = []

    def beside(self, receipt_id: str, values: dict) -> None:
        assert any(r.get("receiptId") == receipt_id for r in self.kept()), "given before its receipt was kept"
        self.beside_seen.append((receipt_id, values))
