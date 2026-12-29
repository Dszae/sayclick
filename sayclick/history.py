"""What happened, for the Activity tab. Kept in memory unless the user chooses to keep it on disk."""

import json
import re
import time
from collections import deque
from pathlib import Path

LIMIT = 1000
_TYPED = re.compile(r"(Typ(?:e|ing) )“.*”|((?:command window \(.*?\)|run something|send a message|exactly)): .*")


def without_typed(text: str) -> str:
    """Questions and steps quote what is about to be typed. The history must not."""
    return _TYPED.sub(lambda m: f"{m[1]}some text" if m[1] else m[2], text)


class History:
    def __init__(self, path: Path, keep: bool = False):
        self.path, self.keep = path, keep
        self.entries: deque[dict] = deque(maxlen=LIMIT)
        if keep and path.exists():
            lines = path.read_text("utf-8", errors="replace").splitlines()
            for line in lines[-LIMIT:]:
                try:
                    entry = json.loads(line)
                    self.entries.append({k: entry[k] for k in ("at", "kind", "text")})
                except (ValueError, KeyError, TypeError):
                    pass  # half a line after a crash
            if len(lines) > LIMIT:
                self._rewrite()

    def add(self, kind: str, text: str) -> None:
        """Kinds: heard, plan, action, done, failed, approval, workflow, undo, note."""
        text = text if kind == "heard" else without_typed(text)
        entry = {"at": time.time(), "kind": kind, "text": text[:500]}
        self.entries.append(entry)
        if self.keep:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _rewrite(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in self.entries), "utf-8")

    def set_keep(self, keep: bool) -> None:
        if keep == self.keep:
            return
        self.keep = keep
        self._rewrite() if keep else self.path.unlink(missing_ok=True)

    def clear(self) -> None:
        self.entries.clear()
        self.path.unlink(missing_ok=True)
