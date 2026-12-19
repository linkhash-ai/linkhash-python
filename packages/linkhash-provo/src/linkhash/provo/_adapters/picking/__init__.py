"""Paying or quoting one option at a time, for the paying package's `pay()` and `quote()`.

An option is a URL rail (x402 or MPP), a card, a checkout (UCP over REST or MCP, or ACP), or `discover()`. `via`
is the `rails=` the call was given: what `attach()` or `provo.setup()` returned. For the URL rails, one unpaid
request reads the seller's 402, through a plain copy of your client that can't pay; then the first of your clients
whose rail the seller offers quotes or pays. Sync calls take sync clients and async calls async ones; a client of
the other kind is refused before anything is sent.
"""
