"""Image attachment budgets, metadata probes, resizing and validation."""

import struct
from types import SimpleNamespace

import pytest

from fhl import attachments


def png(w: int, h: int, extra: int = 0) -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">II", w, h)
        + b"\x08\x02\x00\x00\x00"
        + b"\x00" * extra
    )


def test_budget_uses_valid_limits_and_clamps():
    assert attachments.budget({}) == attachments.OUTPUT_MAX
    assert attachments.budget({"image_max_bytes": 1000}) == 1000
    assert attachments.budget({"image_max_bytes": attachments.OUTPUT_MAX + 1}) == attachments.OUTPUT_MAX
    assert attachments.budget({"image_max_bytes": 0}) == attachments.OUTPUT_MAX
    assert attachments.budget({"image_max_bytes": -1}) == attachments.OUTPUT_MAX
    assert attachments.budget({"image_max_bytes": True}) == attachments.OUTPUT_MAX


def test_read_reads_at_most_input_limit_plus_one(tmp_path, monkeypatch):
    monkeypatch.setattr(attachments, "INPUT_MAX", 4)
    path = tmp_path / "data"
    path.write_bytes(b"123456")
    assert attachments.read(path) == b"12345"


def test_image_size_reads_png_gif_jpeg_and_webp_headers():
    assert attachments._image_size(png(12, 34), "image/png") == (12, 34)
    assert attachments._image_size(b"short", "image/png") is None
    gif = b"GIF89a" + struct.pack("<HH", 320, 200) + b"\x00\x00"
    assert attachments._image_size(gif, "image/gif") == (320, 200)
    assert attachments._image_size(b"GIF", "image/gif") is None

    sof = b"\xff\xd8\xff\xc0" + struct.pack(">H", 17) + b"\x08" + struct.pack(">HH", 100, 200)
    assert attachments._image_size(sof + b"\x00" * 10, "image/jpeg") == (200, 100)
    assert attachments._image_size(b"\xff\xd8not-jpeg", "image/jpeg") is None
    assert attachments._image_size(b"\xff\xd8\xff\xd8", "image/jpeg") is None
    assert attachments._image_size(b"\xff\xd8\xff\x01\xff\xd0", "image/jpeg") is None
    assert attachments._image_size(b"\xff\xd8\xff\xc0\x00\x01", "image/jpeg") is None
    assert attachments._image_size(b"\xff\xd8\xff\xc0\x00\x07\x08", "image/jpeg") is None

    vp8x = b"\x00" * 12 + b"VP8X" + b"\x00" * 8 + (9).to_bytes(3, "little") + (4).to_bytes(3, "little")
    assert attachments._image_size(vp8x, "image/webp") == (10, 5)
    vp8 = b"\x00" * 12 + b"VP8 " + b"\x00" * 7 + b"\x9d\x01\x2a" + struct.pack("<HH", 0x4100, 0x4020)
    assert attachments._image_size(vp8, "image/webp") == (0x100, 0x20)
    bits = (19) | (29 << 14)
    vp8l = b"\x00" * 12 + b"VP8L" + b"\x00" * 4 + b"\x2f" + bits.to_bytes(4, "little")
    assert attachments._image_size(vp8l, "image/webp") == (20, 30)
    assert attachments._image_size(b"\x00" * 16, "image/webp") is None
    assert attachments._image_size(png(1, 1), "image/bmp") is None


def test_tool_selection_prefers_imagemagick_then_sips(monkeypatch):
    which = {"magick": "/bin/magick", "sips": "/bin/sips"}
    monkeypatch.setattr(attachments.shutil, "which", lambda name: which.get(name))
    assert attachments._tool() == ("imagemagick", "/bin/magick")
    which.pop("magick")
    which.pop("convert", None)
    assert attachments._tool() == ("sips", "/bin/sips")
    which.clear()
    assert attachments._tool() is None


def test_run_tool_builds_commands_and_maps_failures(tmp_path, monkeypatch):
    source, target = tmp_path / "in.png", tmp_path / "out.png"
    source.write_bytes(b"in")
    seen = []
    monkeypatch.setattr(
        attachments.subprocess, "run", lambda cmd, **kw: (seen.append(cmd), SimpleNamespace(returncode=0))[1]
    )
    attachments._run_tool("sips", "/bin/sips", source, target, 100, 50, False)
    assert seen[-1][:4] == ["/bin/sips", "-s", "format", "png"]
    attachments._run_tool("sips", "/bin/sips", source, target, 100, 50, True)
    assert "formatOptions" in seen[-1] and "90" in seen[-1]
    attachments._run_tool("imagemagick", "/bin/magick", source, target, 100, 50, True)
    assert seen[-1][0] == "/bin/magick" and "-quality" in seen[-1] and "100x50" in seen[-1]

    monkeypatch.setattr(attachments.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1))
    with pytest.raises(ValueError, match="could not read"):
        attachments._run_tool("imagemagick", "/bin/magick", source, target, 10, 10, False)

    def missing(*args, **kwargs):
        raise OSError("gone")

    monkeypatch.setattr(attachments.subprocess, "run", missing)
    with pytest.raises(ValueError, match="could not read"):
        attachments._run_tool("imagemagick", "/bin/magick", source, target, 10, 10, False)


def test_prepare_validates_images_and_resizes_only_when_over_limit(monkeypatch):
    data = png(10, 10)
    monkeypatch.setattr(attachments, "INPUT_MAX", 100)
    with pytest.raises(ValueError, match="20 MB"):
        attachments.prepare(b"x" * 101, 1000)
    with pytest.raises(ValueError, match="not a valid image"):
        attachments.prepare(b"not-image", 1000)
    assert attachments.prepare(data, 1000) is data
    with pytest.raises(ValueError, match="too large"):
        attachments.prepare(data, 1)
    monkeypatch.setattr(attachments, "INPUT_MAX", 20_000)
    monkeypatch.setattr(attachments, "_resize", lambda d, mime, limit: b"resized")
    assert attachments.prepare(png(10, 10, extra=2000), attachments.OUTPUT_MIN) == b"resized"


def test_resize_rejects_bad_dimensions_pixels_and_missing_tools(monkeypatch):
    data = png(10, 10)
    monkeypatch.setattr(attachments, "_image_size", lambda d, m: None)
    with pytest.raises(ValueError, match="could not read"):
        attachments._resize(data, "image/png", 1000)
    monkeypatch.setattr(attachments, "_image_size", lambda d, m: (10, 10))
    monkeypatch.setattr(attachments, "_tool", lambda: None)
    with pytest.raises(ValueError, match="ImageMagick"):
        attachments._resize(data, "image/png", 1000)
    monkeypatch.setattr(attachments, "_image_size", lambda d, m: (10_000, 10_000))
    with pytest.raises(ValueError, match="40 MP"):
        attachments._resize(data, "image/png", 1000)


def test_resize_retries_until_under_limit_and_rejects_bad_outputs(monkeypatch, tmp_path):
    data = png(100, 100)
    limits = [2000]
    outputs = []

    def fake_run(kind, path, source, target, width, height, jpeg):
        outputs.append((width, height))
        if len(outputs) == 1:
            target.write_bytes(b"x" * 3000)
        else:
            target.write_bytes(png(10, 10))

    monkeypatch.setattr(attachments, "_image_size", lambda d, m: (100, 100))
    monkeypatch.setattr(attachments, "_tool", lambda: ("imagemagick", "/bin/magick"))
    monkeypatch.setattr(attachments, "_run_tool", fake_run)
    monkeypatch.setattr(attachments, "image_mime", lambda data: "image/png")
    assert attachments._resize(data, "image/png", limits[0]) == png(10, 10)
    assert len(outputs) == 2 and outputs[1][0] < outputs[0][0]

    monkeypatch.setattr(attachments, "_run_tool", lambda *a: outputs.append(1))
    monkeypatch.setattr(attachments, "image_mime", lambda data: "image/jpeg")
    with pytest.raises(ValueError, match="could not read"):
        attachments._resize(png(10, 10), "image/png", 1000)

    def writes_nothing(kind, path, source, target, width, height, jpeg):
        target.unlink(missing_ok=True)

    monkeypatch.setattr(attachments, "_run_tool", writes_nothing)
    with pytest.raises(ValueError, match="could not read"):
        attachments._resize(png(10, 10), "image/png", 1000)

    def never_small(kind, path, source, target, width, height, jpeg):
        target.write_bytes(b"x" * 5000)

    monkeypatch.setattr(attachments, "_run_tool", never_small)
    with pytest.raises(ValueError, match="too large after resizing"):
        attachments._resize(png(10, 10), "image/png", 1000)


def test_image_size_rejects_truncated_jpeg_segments():
    assert attachments._image_size(b"\xff\xd8\xff", "image/jpeg") is None
    assert attachments._image_size(b"\xff\xd8\xff\xe0\x00", "image/jpeg") is None
    assert attachments._image_size(b"\xff\xd8\xff\xc0\x00\x05\x00\x00\x00\x00", "image/jpeg") is None


def test_resize_rejects_an_output_with_the_wrong_format(monkeypatch):
    data = png(10, 10)

    def write_wrong(kind, path, source, target, width, height, jpeg):
        target.write_bytes(png(5, 5))

    monkeypatch.setattr(attachments, "_image_size", lambda d, m: (10, 10))
    monkeypatch.setattr(attachments, "_tool", lambda: ("imagemagick", "/bin/magick"))
    monkeypatch.setattr(attachments, "_run_tool", write_wrong)
    monkeypatch.setattr(attachments, "image_mime", lambda data: "image/jpeg")
    with pytest.raises(ValueError, match="could not read"):
        attachments._resize(data, "image/png", 1000)


def test_resize_gives_up_after_the_eighth_attempt(monkeypatch):
    monkeypatch.setattr(attachments, "_image_size", lambda d, m: (6000, 6000))
    monkeypatch.setattr(attachments, "_tool", lambda: ("imagemagick", "/bin/magick"))

    def never_small(kind, path, source, target, width, height, jpeg):
        target.write_bytes(b"x" * 5000)

    monkeypatch.setattr(attachments, "_run_tool", never_small)
    with pytest.raises(ValueError, match="too large after resizing"):
        attachments._resize(png(10, 10), "image/png", 1000)
