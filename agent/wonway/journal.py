"""Append-only decision journal: every trade, refusal and halt, with the reason."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class Journal:
    def __init__(self, path: str | Path | None = None, keep: int = 5_000) -> None:
        self._path = Path(path) if path else None
        self._keep = keep
        self.entries: list[dict[str, Any]] = []
        if self._path:
            self._path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, now: float, kind: str, **fields: Any) -> dict[str, Any]:
        entry = {"t": round(now, 3), "kind": kind, **fields}
        self.entries.append(entry)
        if len(self.entries) > self._keep:
            del self.entries[: len(self.entries) - self._keep]
        if self._path:
            with self._path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def of_kind(self, *kinds: str) -> list[dict[str, Any]]:
        return [entry for entry in self.entries if entry["kind"] in kinds]

    def tail(self, count: int = 50) -> list[dict[str, Any]]:
        return self.entries[-count:]
