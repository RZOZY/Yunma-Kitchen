"""Static UI fragments (CSS / HTML / JS) for the 雲妈小锅饭 web pages.

Fragments live next to this package as plain UTF-8 (no BOM) text files with LF line
endings, so they can be edited with normal syntax highlighting.  Page builders in the
sub-packages concatenate them in a fixed order; the Python facades (e.g.
``gateway.zy.portal_ui``) then substitute the shared theme placeholders.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent


@lru_cache(maxsize=None)
def read_asset(*parts: str) -> str:
    """Read a fragment under ``gateway/zy/web/`` as UTF-8 text, preserving LF line endings."""
    path = WEB_DIR.joinpath(*parts)
    with path.open("r", encoding="utf-8", newline="") as fh:
        text = fh.read()
    if text.startswith("﻿"):
        raise ValueError(f"UI fragment must be UTF-8 without BOM: {path}")
    if "\r" in text:
        raise ValueError(f"UI fragment must use LF line endings: {path}")
    return text


def join_assets(*paths: str) -> str:
    """Concatenate several fragments given as ``"sub/dir/file.ext"`` relative paths."""
    return "".join(read_asset(*p.split("/")) for p in paths)


__all__ = ["WEB_DIR", "join_assets", "read_asset"]
