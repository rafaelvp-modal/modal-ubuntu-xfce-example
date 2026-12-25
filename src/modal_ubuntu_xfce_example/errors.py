"""Errors the CLI shows as one line instead of a traceback."""


class SteamboxError(Exception):
    """Something the user can act on. The message says what to do."""
