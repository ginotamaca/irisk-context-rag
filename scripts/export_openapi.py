"""Write the API's description to ui/src/api/openapi.json, which the UI's types are generated from.

Run it after changing the API, then rebuild the UI:

    uv run scripts/export_openapi.py
    cd ui && npm run build

tests/test_ui_build.py fails while the file and the API differ, so a change can't be missed.
"""

import json
from pathlib import Path

from irisk_context_rag.web.app import api_description

TARGET = Path(__file__).resolve().parent.parent / "ui" / "src" / "api" / "openapi.json"


def render() -> str:
    return json.dumps(api_description(), indent=2, ensure_ascii=False) + "\n"


def main() -> None:
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    text = render()
    if TARGET.is_file() and TARGET.read_text(encoding="utf-8") == text:
        print(f"Unchanged: {TARGET}")
        return
    TARGET.write_text(text, encoding="utf-8", newline="\n")
    print(f"Written: {TARGET}. Now rebuild the UI: npm run build, in ui/")


if __name__ == "__main__":
    main()
