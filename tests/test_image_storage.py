"""New attachments must never replace an existing saved image."""

from pathlib import Path

from fhl import export

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


def test_saving_after_an_image_was_removed_keeps_every_remaining_attachment(tmp_path):
    first = export.store_image(tmp_path, PNG + b"first")
    second = export.store_image(tmp_path, PNG + b"second")
    third = export.store_image(tmp_path, PNG + b"third")
    second.unlink()
    newest = export.store_image(tmp_path, PNG + b"newest")
    assert first.read_bytes() == PNG + b"first"
    assert third.read_bytes() == PNG + b"third"
    assert newest.read_bytes() == PNG + b"newest"
    assert newest.name == "0004.png"


def test_numbering_continues_across_image_formats(tmp_path):
    folder = tmp_path / "images"
    folder.mkdir()
    (folder / "0007.jpg").write_bytes(b"saved jpeg")
    (folder / "notes.txt").write_text("ignore me")
    image = export.store_image(tmp_path, PNG)
    assert image.name == "0008.png"
    assert (folder / "0007.jpg").read_bytes() == b"saved jpeg"


def test_concurrent_image_writers_with_different_formats_get_distinct_numbers(tmp_path, monkeypatch):
    import threading
    import time

    jpeg = b"\xff\xd8\xff\xe0" + b"\0" * 32
    real_open = Path.open
    entered, release = threading.Event(), threading.Event()
    blocked = []

    def slow_open(self, mode="r", *args, **kwargs):
        if mode == "xb" and not blocked:
            blocked.append(self)
            entered.set()
            release.wait(5)
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", slow_open)
    names = []
    first = threading.Thread(target=lambda: names.append(export.store_image(tmp_path, PNG)))
    first.start()
    assert entered.wait(5)
    second = threading.Thread(target=lambda: names.append(export.store_image(tmp_path, jpeg)))
    second.start()
    time.sleep(0.1)
    release.set()
    first.join(5)
    second.join(5)
    assert len(names) == 2 and len({path.stem for path in names}) == 2


def test_store_image_uses_a_guarded_session_state_lock(tmp_path, monkeypatch):
    image = export.store_image(tmp_path, PNG)
    assert image.name == "0001.png"
    assert (tmp_path / ".state" / "images.lock").is_file()
    monkeypatch.setattr(export, "fcntl", None)
    assert export.store_image(tmp_path, PNG).name == "0002.png"
