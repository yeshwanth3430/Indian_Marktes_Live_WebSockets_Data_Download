"""Exception hierarchy.

Everything the package raises derives from :class:`NubraError`, so a caller can
tell "the capture is broken" apart from bugs in their own code.
"""

from __future__ import annotations


class NubraError(Exception):
    """Base class for every error raised by this package."""


class ConfigError(NubraError):
    """Configuration is missing, malformed, or internally inconsistent."""


class AuthError(NubraError):
    """The Nubra SDK could not be initialised or authenticated."""


class MarketClosedError(NubraError):
    """A fetch was attempted before the market opened for the session."""


class UniverseError(NubraError):
    """The tradable universe could not be resolved from the option chain."""


class FetchError(NubraError):
    """A historical-data request failed after exhausting retries."""
