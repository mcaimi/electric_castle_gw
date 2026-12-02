"""Electric Castle AI gateway."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("electric-castle-gw")
except PackageNotFoundError:  # pragma: no cover - running from a source tree without install
    __version__ = "0.0.0"
