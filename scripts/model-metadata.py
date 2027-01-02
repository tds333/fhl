"""Update the bundled models.dev snapshot; never run as part of a build.

    uv run python scripts/model-metadata.py

The same input produces the same output. Licensing: see THIRD_PARTY_NOTICES.md.
"""
from __future__ import annotations

import hashlib
import json
import urllib.request
from pathlib import Path

from fhl import modelmetadata

ROOT = Path(__file__).resolve().parent.parent

URL = "https://models.dev/api.json"


def main() -> None:
    request = urllib.request.Request(URL, headers={"User-Agent": "fhl-model-metadata"})
    with urllib.request.urlopen(request, timeout=60) as response:
        raw = response.read()
    catalog = json.loads(raw)
    if not isinstance(catalog, dict) or not (models := modelmetadata.build(catalog)):
        raise SystemExit("No model metadata found; the bundled snapshot was not changed.")
    output = {"source": URL, "sha256": hashlib.sha256(raw).hexdigest(), "models": models,
              "services": modelmetadata.build_services(catalog),
              "efforts": modelmetadata.build_efforts(catalog)}
    output_path = ROOT / "src/fhl/data/model-metadata.json"
    output_path.write_text(json.dumps(output, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(f"{output_path}: {len(models)} models, {output_path.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
