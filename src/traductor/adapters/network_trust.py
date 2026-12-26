"""Which certificates the app accepts when it connects: the computer's own, as the browser does."""

from __future__ import annotations


def trust_the_computers_certificates() -> bool:
    """Check every secure connection against the certificates the computer trusts.

    Python packages bring a list of their own. On a company's network that inspects what goes
    through, connections are signed with the company's certificate, which is in the computer and
    not in that list: the browser worked, while the online voices and the captions did not. A
    certificate the computer does not trust is refused, as before.

    To be called once, when the app starts, before anything connects. False where the system
    offers no such check: the packages' own list stays in use.
    """
    try:
        import truststore

        truststore.inject_into_ssl()
    except (ImportError, NotImplementedError):
        return False
    return True
