"""The payment block every rail adapter shares, and what it raises.

One `payment()` block holds one payment, on whichever rail you attached: the first attached client that pays inside
the block owns it, so one chain can mix rails. The block lives in a context variable: asyncio tasks inherit it, and
threads don't. A client won't pay where no block is open, so run a worker thread's work in
`contextvars.copy_context()`.
"""
