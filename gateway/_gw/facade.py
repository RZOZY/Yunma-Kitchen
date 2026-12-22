"""Resolve the gateway entry point without importing it a second time."""

import sys
from types import ModuleType

_entry_point: str


def bind(name: str) -> None:
    global _entry_point
    _entry_point = name


def gw() -> ModuleType:
    return sys.modules[_entry_point]
