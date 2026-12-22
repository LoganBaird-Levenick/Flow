"""The kind of error that is an answer for the user."""

from __future__ import annotations


class Problem(ValueError):
    """Something the user can put right. They get to read the text."""
