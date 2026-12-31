"""Errors whose message can be shown to the user as it is."""

from __future__ import annotations


class NumberCheckError(Exception):
    """Something the user can act on. The message is plain words, with no file contents."""


class FileRefused(NumberCheckError):
    """A file that is too large, of the wrong type, protected or damaged."""


class SetupError(NumberCheckError):
    """The setup file is not valid."""
