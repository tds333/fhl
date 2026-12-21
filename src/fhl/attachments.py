"""Budgets for user-attached images, separate from file previews and model tool output."""

import math
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from fhl.runtime.agent import image_mime

INPUT_MAX = 20_000_000
IMAGES_MAX = 8
# Eight base64 attachments must still fit in the 64 MB message envelope, with room for text.
OUTPUT_MAX = 4_000_000
OUTPUT_MIN = 1024


def budget(cfg: dict[str, Any]) -> int:
    """A session may need a smaller copy for its model or gateway."""
    limit = cfg.get("image_max_bytes")
    return min(limit, OUTPUT_MAX) if type(limit) is int and limit > 0 else OUTPUT_MAX


def read(path: Path) -> bytes:
    with path.open("rb") as f:
        return f.read(INPUT_MAX + 1)


def _image_size(data: bytes, mime: str) -> tuple[int, int] | None:
    if mime == "image/png" and len(data) >= 24:
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if mime == "image/gif" and len(data) >= 10:
        return int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
    if mime == "image/jpeg":
        pos = 2
        sof = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
        while pos < len(data):
            if data[pos] != 0xFF:
                return None
            while pos < len(data) and data[pos] == 0xFF:
                pos += 1
            if pos >= len(data):
                return None
            marker = data[pos]
            pos += 1
            if marker in (0x00, 0xD8, 0xD9, 0xDA):
                return None
            if marker == 0x01 or 0xD0 <= marker <= 0xD7:
                continue
            if pos + 2 > len(data):
                return None
            length = int.from_bytes(data[pos : pos + 2], "big")
            if length < 2 or pos + length > len(data):
                return None
            if marker in sof:
                if length < 7:
                    return None
                return (int.from_bytes(data[pos + 5 : pos + 7], "big"), int.from_bytes(data[pos + 3 : pos + 5], "big"))
            pos += length
        return None
    if mime == "image/webp":
        kind = data[12:16]
        if kind == b"VP8X" and len(data) >= 30:
            return (int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1)
        if kind == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
            return (int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(data[28:30], "little") & 0x3FFF)
        if kind == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
            bits = int.from_bytes(data[21:25], "little")
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    return None


def _tool() -> tuple[str, str] | None:
    for name in ("magick", "convert"):
        path = shutil.which(name)
        if path:
            return "imagemagick", path
    path = shutil.which("sips")
    return ("sips", path) if path else None


def _run_tool(kind: str, path: str, source: Path, target: Path, width: int, height: int, jpeg: bool) -> None:
    if kind == "sips":
        command = [path, "-s", "format", "jpeg" if jpeg else "png"]
        if jpeg:
            command += ["-s", "formatOptions", "90"]
        command += ["-Z", str(max(width, height)), str(source), "--out", str(target)]
    else:
        command = [
            path,
            "-limit",
            "memory",
            "512MiB",
            "-limit",
            "map",
            "1GiB",
            f"{source}[0]",
            "-auto-orient",
            "-strip",
            "-resize",
            f"{width}x{height}",
        ]
        if jpeg:
            command += ["-quality", "90"]
        command.append(str(target))
    target.unlink(missing_ok=True)
    try:
        done = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("could not read this image") from exc
    if done.returncode != 0:
        raise ValueError("could not read this image")


def _resize(data: bytes, mime: str, limit: int) -> bytes:
    size = _image_size(data, mime)
    if not size or size[0] <= 0 or size[1] <= 0:
        raise ValueError("could not read this image")
    width, height = size
    if width * height > 40_000_000:
        raise ValueError("too many pixels · limit 40 MP")
    tool = _tool()
    if tool is None:
        raise ValueError("too large · install ImageMagick to resize")
    jpeg = mime == "image/jpeg"
    suffix = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}[mime]
    with tempfile.TemporaryDirectory(prefix="fhl-image-") as folder:
        root = Path(folder)
        source = root / ("input" + suffix)
        source.write_bytes(data)
        target = root / ("output.jpg" if jpeg else "output.png")
        scale = min(1.0, 4096 / max(width, height))
        for _ in range(8):
            target.unlink(missing_ok=True)
            _run_tool(
                tool[0], tool[1], source, target, max(1, round(width * scale)), max(1, round(height * scale)), jpeg
            )
            written = target.stat().st_size if target.exists() else 0
            if written <= 0:
                raise ValueError("could not read this image")
            if written <= limit:
                out = target.read_bytes()
                expected = "image/jpeg" if jpeg else "image/png"
                if image_mime(out) != expected:
                    raise ValueError("could not read this image")
                return out
            scale *= min(0.9, math.sqrt(limit / written) * 0.96)
            small = (max(1, round(width * scale)), max(1, round(height * scale)))
            if small == (1, 1):
                break
    raise ValueError("too large after resizing")


def prepare(data: bytes, limit: int) -> bytes:
    """Prepare a user-attached image for the model without re-encoding a fitting
    attachment."""
    if len(data) > INPUT_MAX:
        raise ValueError("too large · limit 20 MB")
    mime = image_mime(data)
    if not mime:
        raise ValueError("not a valid image")
    if len(data) <= limit:
        return data
    if limit < OUTPUT_MIN:
        raise ValueError("too large")
    return _resize(data, mime, limit)
