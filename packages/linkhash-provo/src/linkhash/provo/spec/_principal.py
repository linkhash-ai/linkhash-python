"""Who the agent acts for (a receipt's `principal`): an opaque id, such as "org:acme".

It is written as given to every receipt, which anyone may read, so it must be an id, never a person's name or email.
"""

MAX_PRINCIPAL = 200  # characters


def check(principal: object, where: str = "principal") -> str | None:
    """Return the principal as given, or None.

    Raises:
        ValueError: It isn't a short id: it has spaces, is over 200 characters, or has unprintable characters.
    """
    if principal is None:
        return None
    if (
        not isinstance(principal, str)
        or not 0 < len(principal) <= MAX_PRINCIPAL
        or not principal.isprintable()
        or any(c.isspace() for c in principal)
    ):
        raise ValueError(
            f'{where}: an opaque id of at most {MAX_PRINCIPAL} characters with no spaces ("org:acme"), never a name '
            "or an email: every receipt shows it"
        )
    return principal
