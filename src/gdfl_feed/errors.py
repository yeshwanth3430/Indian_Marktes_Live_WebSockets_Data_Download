"""Exception hierarchy.

Every error the package raises deliberately derives from :class:`GdflError`, so
callers can distinguish "this feed is broken" from bugs in their own code.
"""

from __future__ import annotations


class GdflError(Exception):
    """Base class for every error raised by this package."""


class ConfigError(GdflError):
    """Configuration is missing, malformed, or internally inconsistent."""


class AuthenticationError(GdflError):
    """The GDFL server rejected our credentials."""


class FeedError(GdflError):
    """The feed could not be established or produced an unusable response."""
