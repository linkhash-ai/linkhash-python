"""present(value): a value the test expects to be there (a receipt, a decision, a match, a resolving receipt), or the
test fails saying so. For a value a call may give as None, read where an assert can't come first: inside an
expression or a comprehension, or straight off the call."""


def present[T](value: T | None) -> T:
    assert value is not None, "expected a value here, got None"
    return value
