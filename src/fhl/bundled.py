"""Files shipped under fhl/data, read through importlib.resources.

They load from a checkout, a wheel or an archive.
"""

from importlib import resources

_DATA = resources.files("fhl.data")


def read(name: str) -> str:
    """Read a bundled UTF-8 text file by name, e.g. `prompt.md`."""
    return _DATA.joinpath(name).read_text(encoding="utf-8")
