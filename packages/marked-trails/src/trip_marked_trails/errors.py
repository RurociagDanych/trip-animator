"""Errors shared by the build modules."""


class BuildToolError(RuntimeError):
    """A download or build tool failed; the message carries the tail of its output."""
