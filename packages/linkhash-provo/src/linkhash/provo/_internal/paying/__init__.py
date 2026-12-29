"""Quote and pay on every rail.

`quote()` finds the price and the option to pay with, under your policies, and pays nothing. `pay()` and `apay()`
try each option in your order, one payment block each under one idempotency key, until one pays. The rails' own
work, one option at a time, is in the picking package."""
