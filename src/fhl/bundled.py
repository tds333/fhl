"""Files shipped under fhl/data, read through importlib.resources.

They load from a checkout, a wheel or an archive.
"""

from importlib import resources

_DATA = resources.files("fhl.data")


def read(name: str) -> str:
    """Read a bundled UTF-8 text file by name, e.g. `prompt.md`."""
    return _DATA.joinpath(name).read_text(encoding="utf-8")


def directory(name: str) -> dict[str, bytes]:
    """Every file under the bundled directory *name*, keyed by its relative path with `/` separators."""
    node = _DATA.joinpath(name)
    if not node.is_dir():
        return {}
    found: dict[str, bytes] = {}

    def walk(current, prefix: str) -> None:
        for child in sorted(current.iterdir(), key=lambda p: p.name):
            rel = prefix + child.name
            if child.is_dir():
                walk(child, rel + "/")
            else:
                found[rel] = child.read_bytes()

    walk(node, "")
    return found
