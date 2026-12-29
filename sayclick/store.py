"""Where SayClick keeps its files, and what must never go into them."""

import json
import math
import os
import re
from pathlib import Path

FOLDER = Path(os.environ.get("APPDATA", Path.home())) / "SayClick"


def load(path: Path, default):
    """Read a JSON file. A damaged one is set aside, so the user can still rescue it."""
    try:
        return json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return default
    except (ValueError, UnicodeDecodeError):
        path.replace(path.with_suffix(".damaged.json"))
        return default


def save(path: Path, data) -> None:
    """Write beside the old file, then swap, so a crash can't leave half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = path.with_suffix(".tmp")
    fresh.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    fresh.replace(path)


SECRET_FIELD = re.compile(
    r"pass(word|code|phrase|key)|\bpin\b|\botp\b|one.?time|verification|security code|\bcv[vc]\b|card number|secret"
    r"|api.?key|\btoken\b|private key|पासवर्ड", re.IGNORECASE)
_KNOWN = re.compile(
    r"\b(sk|pk|rk)[-_][\w-]{16,}|\bgh[pousr]_\w{20,}|\bgithub_pat_\w{20,}|\bxox[abprs]-[\w-]{10,}|\bAKIA[0-9A-Z]{16}\b"
    r"|\bAIza[\w-]{30,}|\beyJ[\w-]{10,}\.[\w-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY"
    r"|\b(password|passwd|pwd|api.?key|secret|token)\b\s*[:=]\s*\S+", re.IGNORECASE)
_CARD = re.compile(r"(?<![\d-])\d(?:[ -]?\d){12,18}(?![\d-])")


def _luhn(digits: str) -> bool:
    odd = [int(d) for d in digits[-1::-2]]
    even = [sum(divmod(int(d) * 2, 10)) for d in digits[-2::-2]]
    return (sum(odd) + sum(even)) % 10 == 0


def _random_looking(word: str) -> bool:
    """Generated passwords and keys: one long mixed word with little repetition."""
    if len(word) < 12 or not word.isascii() or re.search(r"[/\\]|://|\.\w{2,4}$|@", word):
        return False
    kinds = sum(bool(re.search(p, word)) for p in (r"[a-z]", r"[A-Z]", r"\d", r"[^\w]"))
    spread = -sum(word.count(c) / len(word) * math.log2(word.count(c) / len(word)) for c in set(word))
    return kinds >= 3 and spread > 3.2


def looks_secret(text: str) -> bool:
    """Errs on the side of yes. Nothing this matches is saved."""
    if _KNOWN.search(text) or any(_luhn(re.sub(r"\D", "", m[0])) for m in _CARD.finditer(text)):
        return True
    words = text.split()
    return len(words) == 1 and _random_looking(words[0])
