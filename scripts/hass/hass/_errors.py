"""Error types and fatal exit helper."""

from __future__ import annotations

import sys
from typing import NoReturn


class HassError(Exception):
    """Domain-specific error (e.g., API failure, invalid input)."""


class HttpError(HassError):
    """A non-2xx REST response; ``status`` lets callers treat 404 as absence."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def die(message: str) -> NoReturn:
    """Print error to stderr and exit."""
    print(f"error: {message}", file=sys.stderr)
    sys.exit(1)
