"""The shared registry: every read the CLI, UI and (later) AI can perform lives here as a typed async function.
Session 1 ships the shape; checks 1–8 land in Session 2."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

CHECKS: dict[str, Callable[..., Awaitable[Any]]] = {}


@dataclass(slots=True)
class CheckResult:
    name: str
    status: str  # PASS | WARN | FAIL | SKIP
    why: str
    fix_hint: str = ""
    evidence: dict = field(default_factory=dict)


def check(name: str):
    def deco(fn):
        CHECKS[name] = fn
        return fn
    return deco
