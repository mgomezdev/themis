"""Export the Themis OpenAPI spec to openapi.json at the repo root.

Run from the repo root:
    python scripts/export_openapi.py

CI uses this + `git diff --exit-code openapi.json` to enforce spec freshness.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "backend"))

with tempfile.TemporaryDirectory(prefix="themis-openapi-") as scratch:   # importing the app makes its data folder: not in the repo
    os.environ["THEMIS_DATA_DIR"] = scratch
    from app.main import app

    spec = app.openapi()
out = Path(__file__).parent.parent / "openapi.json"
out.write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
print(f"Written {out}")
