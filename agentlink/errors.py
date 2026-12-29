"""Error type carrying only safe, user-facing messages."""


class LinkError(Exception):
    """A controlled failure whose message never contains secrets or raw provider output."""
