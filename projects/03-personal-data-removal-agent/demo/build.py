#!/usr/bin/env python3
"""Build index.html: page.html with data.json embedded. Standard library only.

    python3 gen_data.py   # re-run the proof of concept and rewrite data.json
    python3 build.py      # embed data.json into page.html and write index.html
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
MARK = "/*DATA*/null"


def build(page: str, data: dict) -> str:
    """Return the finished page. The data is embedded as one JSON literal in a script tag."""
    assert page.count(MARK) == 1, "page.html must contain the data marker exactly once"
    blob = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    return page.replace(MARK, blob)


def main():
    page = (HERE / "page.html").read_text()
    data = json.loads((HERE / "data.json").read_text())
    out = HERE / "index.html"
    out.write_text(build(page, data))
    print("wrote", out.name, out.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
