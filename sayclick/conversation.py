"""What a sentence means before Claude is involved: control words, corrections, and lists of tasks."""

import difflib
import re
import unicodedata


def plain(text: str) -> str:
    """Lower case, no punctuation. Keeps vowel signs, which \\w throws away and Nepali needs."""
    text = text.replace("’", "'").replace("-", " ").lower()
    kept = "".join(c for c in text if c in " '\n" or unicodedata.category(c)[0] in "LMN")
    return " ".join(kept.split())


def _set(*phrases: str) -> set[str]:
    return {plain(p) for p in phrases}


# Heard on their own, these act at once instead of going to Claude.
STOP_WORDS = _set("stop", "stop it", "stop that", "stop now", "stop stop", "stop everything", "emergency stop", "cancel",
                  "wait stop", "please stop", "रोक", "रोक्नुहोस्", "रोक्नुस्", "रोकिनुहोस्", "बन्द गर", "बन्द गर्नुहोस्")
YES_WORDS = _set("allow it", "go ahead", "yes go ahead",  # not a bare "yes", which turns up in any conversation
                 "हुन्छ गर", "हुन्छ गर्नुहोस्", "ल गर")
NO_WORDS = _set("no", "don't", "dont", "refuse", "no don't", "नगर", "नगर्नुहोस्", "हुँदैन", "पर्दैन")
CANCEL_ALL = _set("cancel everything", "cancel all", "cancel all tasks", "clear the queue", "clear the list", "सबै रद्द गर")
PAUSE = _set("pause", "pause it", "wait", "hold on", "wait a moment", "wait a second", "पर्ख", "पर्खनुहोस्", "एकछिन")
RESUME = _set("resume", "continue", "carry on", "keep going", "go on", "जारी राख", "जारी राख्नुहोस्")
RETRY = _set("try again", "try that again", "try it again", "do it again", "retry", "फेरि गर", "फेरि प्रयास गर",
             "फेरि कोसिस गर")
SKIP = _set("skip", "skip it", "skip this", "skip that", "skip this one", "next task", "छोड", "यो छोड")
UNDO = _set("undo", "undo that", "undo it", "undo the last action", "cancel the last action", "cancel last action",
            "take that back", "reverse that", "अघिल्लो रद्द गर", "फिर्ता गर")
EXPLAIN = _set("explain what you're doing", "explain what you are doing", "what are you doing", "what's happening",
               "what is happening", "what are you doing now", "why did you do that", "के गर्दैछौ", "के गर्दै हुनुहुन्छ")
CONTROL = STOP_WORDS | CANCEL_ALL | PAUSE | RESUME | RETRY | SKIP | UNDO | EXPLAIN | YES_WORDS | NO_WORDS

WRONG = re.compile(
    r"(no|nope|wrong|not (that|this|what|there)|that's (not|wrong)|that is (not|wrong)|that isn't|i (meant|said)|"
    r"(click |try |use |select |choose |open )?the other (one|button|tab|window|link|file)|other one|go back)\b", re.IGNORECASE)
WRONG_NEPALI = ("होइन", "त्यो होइन", "अर्को", "गलत")

_CLIP = re.compile(
    r"(?:please )?(summari[sz]e|rewrite|translate|format|tidy up|tidy|clean up|explain) "
    r"(?:the |my |this |what i(?:'ve)? (?:just )?)?(clipboard|copied text|copied code|copied|selected text|selected code|selection)"
    r"(?: (.+))?")
_SAVE = re.compile(r"(?:please )?(?:save|remember) (?:that|this|it|what (?:you|we) (?:just )?did) as (?:a |my )?"
                   r"(?:workflow |command )?(?:called |named )?(.+)")
_TEACH = re.compile(r"(?:start |turn on |open )?(?:teach mode|teaching mode)|(?:let me teach you|watch me)(?: (?:how )?(?:to )?(.+))?")
_TEACH_END = _set("stop teaching", "stop teach mode", "stop recording", "finish recording", "done teaching", "i'm done",
                  "that's it", "stop watching")
_FOCUS = re.compile(r"(?:(start|turn on|enter|stop|turn off|leave|exit|end) )?focus mode(?: (on|off))?")
_LATER = re.compile(r"(?:and )?(?:then|after that|afterwards|next|when you're done|once you're done)[, ]+(.+)", re.IGNORECASE | re.DOTALL)


def understand(text: str, *, running=False, paused=False, blocked=False, teaching=False) -> tuple[str, str]:
    """(what to do, the words it needs). "say" means it's an ordinary request."""
    said = plain(text)
    if teaching and said in _TEACH_END | STOP_WORDS:
        return "teach_end", ""
    if said in CANCEL_ALL:
        return "cancel_all", ""
    if said in STOP_WORDS and (running or blocked):
        return "stop", ""
    if said in PAUSE and running and not paused:
        return "pause", ""
    if said in RESUME and paused:
        return "resume", ""
    if blocked and said in RETRY | RESUME:
        return "retry", ""
    if said in RETRY and not running:
        return "again", ""
    if said in SKIP and blocked:
        return "skip", ""
    if said in UNDO:
        return "undo", ""
    if said in EXPLAIN:
        return "explain", ""
    if m := _FOCUS.fullmatch(said):
        return "focus", "off" if m[2] == "off" or m[1] in ("stop", "turn off", "leave", "exit", "end") else "on"
    if m := _TEACH.fullmatch(said):
        return "teach", m[1] or ""
    if m := _SAVE.fullmatch(said):
        return "save", m[1]
    if m := _CLIP.fullmatch(said):
        return "clipboard", "|".join((m[1], m[2], m[3] or ""))
    if running and (m := _LATER.match(text.strip())):
        return "later", m[1].strip()
    if is_correction(text):
        return "wrong", text
    return "say", text


def is_correction(text: str) -> bool:
    said = plain(text)
    return bool(WRONG.match(said)) or any(said == w or said.startswith(w + " ") for w in WRONG_NEPALI)


# Words that begin a new activity. "type", "click" or "save" carry on with the last one, and Claude does
# those faster together than apart.
_START = (r"(?:please )?(?:open|launch|start|run|search|go to|prepare|set up|organi[sz]e|create|make|close|play|check|find"
          r"|send|email|download|show|switch to|turn (?:on|off))\b")
_THEN = r"(?:\s*[,;.]?\s*(?:and\s+)?\b(?:then|after that|afterwards|finally)\b,?\s+)"
_AND = r"(?:\s*[,;]\s*(?:and\s+)?|\s+and\s+)"
_WRITING = re.compile(r"\b(write|type|say|saying|reply|message|tell|dictate|translate)\b", re.IGNORECASE)


def split_tasks(text: str) -> list[str]:
    """Break "open X, search for Y, then prepare Z" into tasks. When in doubt, leave it whole."""
    text = text.strip()
    lines = [re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    if len(lines) > 1:
        return [part for line in lines for part in split_tasks(line)]
    # Quoted text is what to write, so hide it from the search but keep positions.
    hidden = re.sub(r"“[^”]*”|\"[^\"]*\"", lambda m: "_" * len(m[0]), text)
    parts, begin, sure = [], 0, False
    for m in re.finditer(rf"(?P<then>{_THEN}|\s*त्यसपछि\s*)|{_AND}|(?<=[.!?])\s+", hidden, re.IGNORECASE):
        nepali = "त्यसपछि" in m[0]
        if m.start() <= begin or not (nepali or re.match(_START, hidden[m.end():], re.IGNORECASE)):
            continue
        if not m["then"] and _WRITING.search(hidden[begin:m.start()]):
            continue
        parts.append(text[begin:m.start()])
        begin, sure = m.end(), sure or bool(m["then"])
    parts.append(text[begin:])
    if len(parts) < 3 and not sure:
        return [text]
    return [p for p in (re.sub(r"^(?:first|finally)[, ]+", "", p.strip(" ,;.!"), flags=re.IGNORECASE) for p in parts) if p]


def correction(text: str, recent: list[str]) -> str:
    """Give Claude what it needs to understand "not that one"."""
    did = "; ".join(recent) or "nothing yet"
    return (f"{text}\n(The user is correcting you. Your latest actions, oldest first: {did}. Look at the screen, work out "
            "which one they mean, and don't repeat it. If two readings are equally likely, ask.)")


def second_try(task: str, problem: str, succeeded: list[str]) -> str:
    did = "; ".join(succeeded) or "nothing"
    return (f"{task}\n(This is another try. Last time: {problem or 'it did not finish'}. These steps ran: {did}. Look at the "
            "screen first, don't redo what already worked, and don't repeat the step that failed in the same way.)")


def changed_words(heard: str, meant: str) -> tuple[str, str] | None:
    """The one short phrase the user corrected, or None if they rewrote more than that."""
    a, b = [w.strip(".,!?।") for w in heard.split()], [w.strip(".,!?।") for w in meant.split()]
    edits = [e for e in difflib.SequenceMatcher(None, a, b, False).get_opcodes() if e[0] != "equal"]
    if len(edits) != 1 or edits[0][0] != "replace":
        return None
    _, i, j, k, m = edits[0]
    return (" ".join(a[i:j]), " ".join(b[k:m])) if j - i <= 3 and m - k <= 3 and len(a) > j - i else None
