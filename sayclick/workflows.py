"""Workflows, personal commands and word fixes. Steps name controls and apps, never screen positions."""

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import quote_plus

from . import store
from .apps import PROFILES
from .conversation import CONTROL, plain

NEEDS = {  # what each kind of step must have
    "open_app": "name", "switch_app": "name", "open_url": "url", "left_click": "name", "double_click": "name",
    "right_click": "name", "type": "text", "key": "text", "scroll": "scroll_direction", "wait": "duration", "task": "text",
    "you": "text"}  # "you" hands over to the user, for a password for instance
COMMAND_ACTIONS = ("open_app", "open_url", "key")
PARAM = re.compile(r"\{(\w+)\}")
_FILLER = {"please", "my", "the", "a", "an"}


class Invalid(ValueError):
    """Something the user has to change. The message is for them."""


@dataclass
class Workflow:
    name: str
    steps: list[dict] = field(default_factory=list)
    params: dict[str, str] = field(default_factory=dict)  # name -> usual value, "" to ask each time
    approved: bool = False  # the user has seen these exact steps and said yes to running them


@dataclass
class Command:
    phrase: str
    aliases: list[str] = field(default_factory=list)
    workflow: str = ""
    action: dict | None = None


def describe_step(step: dict) -> str:
    do, name = step.get("do", ""), step.get("name", "")
    where = f" in {PROFILES.get(step['app'], (step['app'].removesuffix('.exe'),))[0]}" if step.get("app") and do not in ("open_app", "switch_app") else ""
    if step.get("unsure"):
        return f"{step['unsure']}{where}"
    kind = f" {step['kind'].lower()}" if step.get("kind") else ""
    text = " ".join(str(step.get("text", "")).split())
    return {
        "open_app": f"Open {name}", "switch_app": f"Switch to {name}", "open_url": f"Open {step.get('url', '')}",
        "left_click": f"Click the “{name}”{kind}", "double_click": f"Double-click the “{name}”{kind}",
        "right_click": f"Right-click the “{name}”{kind}", "type": f"Type “{text[:80]}”", "key": f"Press {text}",
        "scroll": f"Scroll {step.get('scroll_direction', '')}", "wait": f"Wait {step.get('duration', '')} seconds",
        "task": f"Ask Claude: {text[:100]}", "you": f"You: {text[:100]}"}.get(do, do) + where


def check_step(step: dict) -> None:
    do = step.get("do")
    if step.get("unsure"):
        raise Invalid(f"One step needs your help: {step['unsure']}. Edit or delete it.")
    if do not in NEEDS:
        raise Invalid(f"“{do}” isn't something a workflow can do.")
    if step.get(NEEDS[do]) in (None, ""):
        raise Invalid(f"The step “{describe_step(step)}” is missing its {NEEDS[do].replace('_', ' ')}.")
    if do == "wait" and not (isinstance(step["duration"], (int, float)) and 0 <= step["duration"] <= 30):
        raise Invalid("A wait can be up to 30 seconds.")
    if do == "scroll" and step["scroll_direction"] not in ("up", "down", "left", "right"):
        raise Invalid("Scroll up, down, left or right.")
    if any(store.looks_secret(v) for v in step.values() if isinstance(v, str)):
        raise Invalid("A step seems to contain a password or key. SayClick won't save those.")


def used_params(steps: list[dict]) -> list[str]:
    found = [m for step in steps for v in step.values() if isinstance(v, str) for m in PARAM.findall(v)]
    return list(dict.fromkeys(found))


def fill(step: dict, params: dict[str, str]) -> dict:
    """Put the values in. Braces that aren't one of the workflow's parameters stay as they are."""
    def put(key, value):
        if not isinstance(value, str):
            return value
        return PARAM.sub(lambda m: (quote_plus(params[m[1]]) if key == "url" else params[m[1]]) if m[1] in params else m[0], value)
    return {k: put(k, v) for k, v in step.items()}


def _pattern(phrase: str) -> re.Pattern:
    """Matches the phrase as people say it: any case or punctuation, with or without "my" and "please"."""
    gap, filler = r"[\s,.!?।'\"-]+", f"(?:(?:{'|'.join(_FILLER)})[\\s,]+)?"
    out = []
    for part in re.findall(r"\{\w+\}|[^\s{}]+", phrase):
        if m := PARAM.fullmatch(part):
            out.append(rf"(?P<{m[1]}>.+?)")
        elif (word := plain(part)) and word not in _FILLER:
            out.append(filler + r"\s+".join(map(re.escape, word.split())))
    return re.compile(gap.join(out) + r"[\s,.!?।]*", re.IGNORECASE)


def _key(phrase: str) -> str:
    words = plain(PARAM.sub(" 0param0 ", phrase)).split()
    return " ".join(w for w in words if w not in _FILLER)


class Library:
    def __init__(self, path: Path):
        self.path = path
        data = store.load(path, {})
        known = {"do", "name", "kind", "ident", "nth", "count", "app", "text", "url", "repeat", "duration", "unsure",
                 "scroll_direction", "scroll_amount"}
        self.workflows, self.commands = [], []
        for item in data.get("workflows", []):
            steps = [{k: v for k, v in s.items() if k in known} for s in item.get("steps", [])]
            self.workflows.append(Workflow(item["name"], steps, item.get("params", {}), item.get("approved") is True))
        for item in data.get("commands", []):
            self.commands.append(Command(item["phrase"], item.get("aliases", []), item.get("workflow", ""), item.get("action")))
        self.words: dict[str, str] = data.get("words", {})

    def _save(self) -> None:
        store.save(self.path, {"workflows": [asdict(x) for x in self.workflows],
                               "commands": [asdict(x) for x in self.commands], "words": self.words})

    # ------------------------------------------------------------ workflows

    def workflow(self, name: str) -> Workflow | None:
        return next((x for x in self.workflows if plain(x.name) == plain(name)), None)

    def _check_phrases(self, phrases: list[str], ignore=None) -> None:
        taken = {}
        for wf in self.workflows:
            if wf is not ignore:
                taken[_key(wf.name)] = f"the workflow “{wf.name}”"
        for command in self.commands:
            if command is not ignore:
                taken.update({_key(p): f"the command “{command.phrase}”" for p in (command.phrase, *command.aliases)})
        seen = set()
        for phrase in phrases:
            key = _key(phrase)
            if not key.replace("0param0", "").strip():
                raise Invalid("Give it a name you can say.")
            if plain(phrase) in CONTROL:
                raise Invalid(f"“{phrase}” already controls SayClick. Pick other words.")
            if key in seen:
                raise Invalid(f"“{phrase}” is there twice.")
            if key in taken:
                raise Invalid(f"“{phrase}” is already used by {taken[key]}.")
            names = PARAM.findall(phrase)
            if len(names) != len(set(names)) or any(not n.isidentifier() for n in names):
                raise Invalid(f"Use each {{name}} in “{phrase}” once, starting with a letter.")
            seen.add(key)

    def put_workflow(self, wf: Workflow, old: Workflow | None = None) -> None:
        """Add a workflow, or replace `old` with it. Commands follow a new name."""
        wf.name = wf.name.strip()
        self._check_phrases([wf.name], ignore=old)
        if not wf.steps:
            raise Invalid("Add at least one step.")
        for step in wf.steps:
            check_step(step)
        if any(store.looks_secret(v) for v in wf.params.values()):
            raise Invalid("A usual value looks like a password or key. SayClick won't save those.")
        names = dict.fromkeys(used_params(wf.steps), "")
        wf.params = {k: wf.params.get(k, "") for k in names}
        wf.approved = bool(old and old.approved and old.steps == wf.steps and wf.approved)
        if old:
            self.workflows[self.workflows.index(old)] = wf
            for command in self.commands:
                if plain(command.workflow) == plain(old.name):
                    command.workflow = wf.name
        else:
            self.workflows.append(wf)
        self._save()

    def approve(self, wf: Workflow) -> None:
        wf.approved = True
        self._save()

    def delete_workflow(self, wf: Workflow) -> None:
        self.workflows.remove(wf)
        self.commands = [c for c in self.commands if plain(c.workflow) != plain(wf.name)]
        self._save()

    # ------------------------------------------------------------ commands

    def put_command(self, command: Command, old: Command | None = None) -> None:
        command.phrase = command.phrase.strip()
        command.aliases = [a.strip() for a in command.aliases if a.strip()]
        self._check_phrases([command.phrase, *command.aliases], ignore=old)
        if command.workflow:
            if not self.workflow(command.workflow):
                raise Invalid(f"There's no workflow called “{command.workflow}”.")
            command.action = None
        elif command.action:
            if command.action.get("do") not in COMMAND_ACTIONS:
                raise Invalid("A command can open an app or a website, press a shortcut, or run a workflow.")
            check_step(command.action)
        else:
            raise Invalid("Choose what the command does.")
        if old:
            self.commands[self.commands.index(old)] = command
        else:
            self.commands.append(command)
        self._save()

    def delete_command(self, command: Command) -> None:
        self.commands.remove(command)
        self._save()

    def match(self, text: str) -> tuple[Workflow | None, dict | None, dict[str, str]] | None:
        """(workflow, single action, parameter values) for a spoken phrase."""
        text = re.sub(r"^(?:hey |please |can you |could you )+", "", text.strip(), flags=re.IGNORECASE)
        for command in self.commands:
            for phrase in (command.phrase, *command.aliases):
                if m := _pattern(phrase).fullmatch(text):
                    wf = self.workflow(command.workflow) if command.workflow else None
                    if wf or command.action:
                        return wf, fill(command.action, m.groupdict()) if command.action else None, m.groupdict()
        bare = re.sub(r"^(?:run|start|do|execute|launch)\s+(?:the\s+|my\s+)?(?:workflow\s+)?|\s+workflow[.!]?$", "", text,
                      flags=re.IGNORECASE)
        for wf in self.workflows:
            if m := _pattern(wf.name).fullmatch(text) or _pattern(wf.name).fullmatch(bare):
                return wf, None, m.groupdict()
        return None

    # ------------------------------------------------------------ word fixes

    def put_word(self, heard: str, meant: str) -> None:
        heard, meant = heard.strip(), meant.strip()
        if not plain(heard) or not meant or heard == meant:
            raise Invalid("Fill in both what it hears and what you mean.")
        if plain(heard) in CONTROL:
            raise Invalid(f"“{heard}” controls SayClick, so it can't be replaced.")
        self.words[heard.lower()] = meant
        self._save()

    def delete_word(self, heard: str) -> None:
        self.words.pop(heard, None)
        self._save()

    def fix(self, text: str) -> str:
        """Swap in the user's words, longest first, and only whole words."""
        if not self.words or plain(text) in CONTROL:
            return text
        edge = r"[\w\u0900-\u0963]"  # letters, and the Devanagari signs \w leaves out
        words = "|".join(re.escape(h) for h in sorted(self.words, key=len, reverse=True))
        return re.sub(rf"(?<!{edge})(?:{words})(?!{edge})", lambda m: self.words[m[0].lower()], text, flags=re.IGNORECASE)
