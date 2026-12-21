"""Large screenshots go to the scripted model as bounded copies, not the originals."""

import base64
import os
import random
import struct
import zlib

import pytest
from fakes import FakeResponses, say
from repl_driver import Driver

from fhl import attachments, inputs, session
from fhl import config as fhl_config

requires_tool = pytest.mark.skipif(attachments._tool() is None,
                                  reason='requires ImageMagick or sips')

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
JPEG = base64.b64decode(
    '/9j/4AAQSkZJRgABAQAAAAAAAAD/2wBDABALDA4MChAODQ4SERATGCgaGBYWGDEjJR0oOjM9PDkz'
    'ODdASFxOQERXRTc4UG1RV19iZ2hnPk1xeXBkeFxlZ2P/2wBDARESEhgVGC8aGi9jQjhCY2NjY2Nj'
    'Y2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2P/wAARCAFAAoADASIA'
    'AhEBAxEB/8QAFwABAQEBAAAAAAAAAAAAAAAAAAECBv/EABUQAQEAAAAAAAAAAAAAAAAAAAAR/8QA'
    'GAEBAQEBAQAAAAAAAAAAAAAAAAIBBAX/xAAVEQEBAAAAAAAAAAAAAAAAAAAAEf/aAAwDAQACEQMR'
    'AD8A58WEei5kFhAQWEBBYQEFhAQWEBBYQEFhAQWEBBYQEFhAQWEBBYQEFhAQWEBBYQEFhAQWEBBY'
    'QEFhAQWEBBYQEFhAQWEBBYQEFhAQWEBBYQEFhAQWEBBYQEFhAQWEBBYQEFhAQWEBBYQEFhAQWEBB'
    'YQFFEtQUBBQEFAQUBBQEFAQUBBQEFAQUBBQEFAQUBBQEFAQUBBQEFAQUBBQEFAQUBBQEFAQUBBQE'
    'FAQUBBQEFAQUBBQEFAQUBBQEFAQUBBQEFAUahE1rI1CFGRqEKMjUIUZGoQoyNQhRkahCjI1CFGRq'
    'EKMjUIUZGoQoyNQhRkahCjI1CFGRqEKMjUIUZGoQoyNQhRkahCjI1CFGRqEKMjUIUZGoQoyNQhRk'
    'ahCjI1CFGRqEKMjUIUZGoQoyNQhRkahCjI1CFGRqEKMjUIUZGoQoyNQhRkahCjI1CFGRqEKMjUIU'
    'WEWES1IRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEB'
    'IRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEh'
    'FhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBoUZRBQogoUQUKIKFEFCiChRBQogoUQUKIKFEFCiC'
    'hRBQogoUQUKIKFEFCiChRBQogoUQUKIKFEFCiChRBQogoUQUKIKFEFCiChRBQogoUQUKIKFEFCiC'
    'hRBQogoUQUKKLCJagsICCwgILCAgsICCwgILCAgsICCwgILCAgsICCwgILCAgsICCwgILCAgsICC'
    'wgILCAgsICCwgILCAgsICCwgILCAgsICCwgILCAgsICCwgILCAgsICCwgILCAgsICCwgILCAgsIC'
    'CwgILCAo1CJUyNQgMjUIDI1CAyNQgMjUIDI1CAyNQgMjUIDI1CAyNQgMjUIDI1CAyNQgMjUIDI1C'
    'AyNQgMjUIDI1CAyNQgMjUIDI1CAyNQgMjUIDI1CAyNQgMjUIDI1CAyNQgMjUIDI1CAyNQgMjUIDI'
    '1CAyNQgMjUIDI1CAyNQgMjUIDI1CAsIsIkSEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhA'
    'SEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBI'
    'RYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhAahFGKSEUBIRQ'
    'EhFASEUBIRQEhFASEUBIRQEhFASEUBIRQEhFASEUBIRQEhFASEUBIRQEhFASEUBIRQEhFASEUBIR'
    'QEhFASEUBIRQEhFASEUBIRQEhFASEUBIRQEhFASEUBIRQEhFASEUBIRQEhFAUUSIKAgoCCgIKAgo'
    'CCgIKAgoCCgIKAgoCCgIKAgoCCgIKAgoCCgIKAgoCCgIKAgoCCgIKAgoCCgIKAgoCCgIKAgoCCgI'
    'KAgoCCgIKAgoCCgNCiVIKAgoCCgIKAgoCCgIKAgoCCgIKAgoCCgIKAgoCCgIKAgoCCgIKAgoCCgI'
    'KAgoCCgIKAgoCCgIKAgoCCgIKAgoCCgIKAgoCCgIKAgoCCgKLCJEFhAQWEBBYQEFhAQWEBBYQEFh'
    'AQWEBBYQEFhAQWEBBYQEFhAQWEBBYQEFhAQWEBBYQEFhAQWEBBYQEFhAQWEBBYQEFhAQWEBBYQEF'
    'hAQWEBBYQEFhAQWEBBYQEFhAQWEBBYQEFhAQWEBBYQGoRYRikhFhASEWEBIRYQEhFhASEWEBIRYQ'
    'EhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhAS'
    'EWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIR'
    'YQFhGhIzCNAMwjQDMI0AzCNAMwjQDMI0AzCNAMwjQDMI0AzCNAMwjQDMI0AzCNAMwjQDMI0AzCNA'
    'MwjQDMI0AzCNAMwjQDMI0AzCNAMwjQDMI0AzCNAMwjQDMI0AzCNAMwjQDMI0AzCNAMwjQDMI0AzC'
    'NAMwjQDMI0AzCNAMwjQDMI0AsIolSQigJCKAkIoCQigJCKAkIoCQigJCKAkIoCQigJCKAkIoCQig'
    'JCKAkIoCQigJCKAkIoCQigJCKAkIoCQigJCKAkIoCQigJCKAkIoCQigJCKAkIoCQigJCKAkIoCQi'
    'gJCKAkIoCQigJCKAkIoCiia1BQogoUQUKIKFEFCiChRBQogoUQUKIKFEFCiChRBQogoUQUKIKFEF'
    'CiChRBQogoUQUKIKFEFCiChRBQogoUQUKIKFEFCiChRBQogoUQUKIKFEFCiChRBQogoUQUKNQiwj'
    'BIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQE'
    'hFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASEWEBIRYQEhFhASE'
    'WEBIRYQEhFhASEWEBIRYQEhFhASEWEBYRoTWswjQUZhGgozCNBRmEaCjMI0FGYRoKMwjQUZhGgoz'
    'CNBRmEaCjMI0FGYRoKMwjQUZhGgozCNBRmEaCjMI0FGYRoKMwjQUZhGgozCNBRmEaCjMI0FGYRoK'
    'MwjQUZhGgozCNBRmEaCjMI0FGYRoKMwjQUZhGgozCNBRmEaCjMI0FGYRoKMwjQUZhGgozCNBRRRL'
    'UFAQUBBQEFAQUBBQEFAQUBBQEFAQUBBQEFAQUBBQEFAQUBBQEFAQUBBQEFAQUBBQEFAQUBBQEFAQ'
    'UBBQEFAQUBBQEFAQUBBQEFAQUBBQFhFEtSEUBIRQEhFASEUBIRQEhFASEUBIRQEhFASEUBIRQEhF'
    'ASEUBIRQEhFASEUBIRQEhFASEUBIRQEhFASEUBIRQEhFASEUBIRQEhFASEUBIRQEhFASEUBIRQEh'
    'FASEUBIRQEhFASEUBIRQEhFAf//Z')

@pytest.fixture()
def screenshot(tmp_path):
    def chunk(name, data):
        return struct.pack('!I', len(data)) + name + data + struct.pack('!I', zlib.crc32(name + data))

    path = tmp_path / 'shot.png'
    rng = random.Random(42)
    rows = b''.join(b'\0' + rng.randbytes(1800 * 3) for _ in range(900))
    header = struct.pack('!2I5B', 1800, 900, 8, 2, 0, 0, 0)
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', zlib.compress(rows, 0))
                     + chunk(b'IEND', b''))
    assert 4_000_000 < path.stat().st_size < 20_000_000
    return path

def sent_image(model):
    part = model.requests[0]['input'][-1]['content'][-1]
    assert part['type'] == 'input_image' and part['image_url'].startswith('data:image/png;base64,')
    data = base64.b64decode(part['image_url'].split(',')[1])
    assert 0 < len(data) <= 4_000_000
    assert data.startswith(b'\x89PNG\r\n\x1a\n')
    w, h = struct.unpack_from('!II', data, 16)
    assert 0 < w < 1800 and abs(w - 2 * h) <= 1
    return data

@requires_tool
@pytest.mark.parametrize('kind', ['named', 'clipboard', 'drop'])
def test_terminal_large_image(tmp_path, screenshot, monkeypatch, kind):
    original = screenshot.read_bytes()
    model = FakeResponses([[say('A screenshot.')]])
    try:
        fhl_config.save_setting('provider', 'openai-responses')
        fhl_config.save_setting('api_base', model.url)
        driver = Driver(session.create(tmp_path, interactive=True), tmp_path)
        try:
            if kind == 'clipboard':
                monkeypatch.setattr(inputs, 'clipboard_image', lambda: original)
                token = driver.app.paste_image()
                assert token
            elif kind == 'drop':
                token = driver.app.on_paste(str(screenshot))
                assert token.strip() == '[Image #1]'
            else:
                token = screenshot.name
            driver.turn('Review ' + token)
        finally:
            driver.quit()
        sent_image(model)
        assert screenshot.read_bytes() == original
    finally:
        model.close()

@requires_tool
def test_fitting_bytes_are_untouched_and_smaller_gateway_budgets_keep_jpeg():
    assert attachments.prepare(PNG, len(PNG)) is PNG
    assert attachments.prepare(JPEG, len(JPEG)) is JPEG
    copy = attachments.prepare(JPEG, 2000)
    assert len(copy) <= 2000
    assert copy.startswith(b'\xff\xd8\xff')
    size = attachments._image_size(copy, "image/jpeg")
    assert size is not None
    w, h = size
    assert w > 0 and abs(w - 2 * h) <= 1

def test_large_corrupt_and_oversize_terminal_images_are_not_attached(tmp_path):
    path = tmp_path / 'bad.png'
    with path.open('wb') as stream:
        stream.write(b'\x89PNG\r\n\x1a\n')
        stream.truncate(20_000_001)
    found, notes = inputs.find_images(path.name, tmp_path)
    assert not found and '20 MB' in notes[0]
    with path.open('r+b') as stream:
        stream.truncate(20_000_000)
    found, notes = inputs.find_images(path.name, tmp_path)
    assert not found and 'could not read' in notes[0]

def test_missing_resizer_explains_the_requirement(monkeypatch):
    monkeypatch.setattr(attachments.shutil, 'which', lambda name: None)
    with pytest.raises(ValueError, match=r'too large .*ImageMagick'):
        attachments.prepare(PNG + b'\0' * 2048, 1024)

def test_resizing_uses_an_external_tool(tmp_path, monkeypatch):
    binary = tmp_path / 'bin'
    binary.mkdir()
    output = tmp_path / 'result.png'
    output.write_bytes(PNG)
    log = tmp_path / 'args'
    tool = binary / 'magick'
    tool.write_text(
        '#!/bin/sh\n'
        'printf "%s\\n" "$@" > "$FAKE_ARGS"\n'
        'for last; do :; done\n'
        'cp "$FAKE_OUTPUT" "$last"\n')
    tool.chmod(0o755)
    monkeypatch.setenv('PATH', str(binary) + os.pathsep + os.environ.get('PATH', ''))
    monkeypatch.setenv('FAKE_ARGS', str(log))
    monkeypatch.setenv('FAKE_OUTPUT', str(output))
    assert attachments.prepare(PNG + b'\0' * 2048, 1024) == PNG
    args = log.read_text().splitlines()
    assert args[args.index('-resize') + 1] == '1x1'

def test_multiple_named_images_respect_the_space_left_by_pastes(tmp_path):
    for number in range(3):
        (tmp_path / f'{number}.png').write_bytes(PNG)
    found, notes = inputs.find_images('0.png 1.png 2.png', tmp_path, remaining=2)
    assert [data for _, data in found] == [PNG, PNG]
    assert len(notes) == 1 and '8 images' in notes[0]
