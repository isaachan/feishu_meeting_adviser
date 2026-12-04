"""Shared installer errors for platform update handoff."""


class InstallError(Exception):
    """A handoff step failed; the message is safe to show to the user."""


class ManualUpdateRequired(InstallError):
    """This install cannot be replaced in place; point the user at the archive."""
