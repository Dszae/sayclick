"""The window for looking at and changing what SayClick knows: tasks, workflows, commands, words, activity, clipboard."""

import copy
import time

from PySide6.QtCore import Qt, Slot
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView,
                               QInputDialog, QLabel, QLineEdit, QListWidget, QMessageBox, QPlainTextEdit, QPushButton,
                               QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .tasks import PENDING, STOPPED, WAITING
from .workflows import Command, Invalid, Workflow, check_step, describe_step, used_params

STATUS = {PENDING: "Waiting", WAITING: "Needs your answer"}
# Step types as the user sees them: what each one is called, and what its main box asks for.
STEPS = {
    "open_app": ("Open an app", "name", "App name, as in the Start menu"),
    "switch_app": ("Switch to an app", "name", "App name"),
    "open_url": ("Open a website", "url", "Address, such as github.com"),
    "left_click": ("Click", "name", "The words on the button or link"),
    "double_click": ("Double-click", "name", "The name of the item"),
    "right_click": ("Right-click", "name", "The name of the item"),
    "type": ("Type text", "text", "What to type"),
    "key": ("Press keys", "text", "Such as ctrl+s or enter"),
    "scroll": ("Scroll", "scroll_direction", "up or down"),
    "wait": ("Wait", "duration", "Seconds, up to 30"),
    "task": ("Ask Claude", "text", "Say what to do in your own words"),
    "you": ("Let me do it", "text", "What you'll do yourself, such as “sign in”")}
DOES = {"workflow": "Run a workflow", "open_app": "Open an app", "open_url": "Open a website", "key": "Press keys"}


def button(text, action, name="") -> QPushButton:
    b = QPushButton(text, objectName=name)
    b.clicked.connect(lambda: action())
    b.setAutoDefault(False)
    return b


def row(*parts) -> QHBoxLayout:
    lay = QHBoxLayout()
    for part in parts:
        lay.addStretch() if part is None else lay.addWidget(part)
    return lay


def table(*columns, name: str) -> QTreeWidget:
    t = QTreeWidget()
    t.setHeaderLabels(columns)
    t.setRootIsDecorated(False)
    t.setUniformRowHeights(True)
    t.setAccessibleName(name)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    return t


def quiet(text: str) -> QLabel:
    return QLabel(text, objectName="status", wordWrap=True)


class StepDialog(QDialog):
    def __init__(self, parent, step: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle("Step")
        self.step = step or {"do": "open_app"}
        self.kind, self.value, self.app = QComboBox(), QLineEdit(), QLineEdit(self.step.get("app", ""))
        for do, (label, _, _) in STEPS.items():
            self.kind.addItem(label, do)
        self.kind.setCurrentIndex(max(0, self.kind.findData(self.step["do"])))
        self.value.setText(str(self.step.get(STEPS[self.kind.currentData()][1], "")))
        self.app.setPlaceholderText("Any app, or a program such as notepad.exe")
        self.problem = QLabel(objectName="problem", wordWrap=True)
        form = QFormLayout(self)
        form.setContentsMargins(20, 20, 20, 20)
        form.setSpacing(12)
        if self.step.get("unsure"):
            form.addRow(quiet(self.step["unsure"] + ". What should this step do?"))
        form.addRow("Do this", self.kind)
        form.addRow("What", self.value)
        form.addRow("Only in", self.app)
        form.addRow(quiet("Use {name} for something that changes each time, such as {project}."))
        form.addRow(self.problem)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.kind.currentIndexChanged.connect(self._hint)
        self._hint()
        self.setFixedWidth(440)

    def _hint(self):
        self.value.setPlaceholderText(STEPS[self.kind.currentData()][2])

    def accept(self):
        do, value = self.kind.currentData(), self.value.text()
        key = STEPS[do][1]
        same = do == self.step["do"] and value == str(self.step.get(key, ""))
        # What Teach Mode learned about the control only holds while the step still means that control.
        step = {k: v for k, v in self.step.items() if k != "unsure"} if same else {"do": do}
        try:
            step[key] = float(value) if key == "duration" else value if do == "type" else value.strip()
            step.pop("app", None)
            if self.app.text().strip():
                step["app"] = self.app.text().strip().lower()
            check_step(step)
        except Invalid as e:
            return self.problem.setText(str(e))
        except ValueError:
            return self.problem.setText("Give the number of seconds.")
        self.step = step
        super().accept()


class Hub(QWidget):
    """`panel` is the orb's Panel, which owns everything shown here."""

    def __init__(self, panel):
        super().__init__(None, Qt.WindowType.Window)
        self.panel = panel
        self.setObjectName("hub")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setWindowTitle("SayClick")
        self.resize(760, 560)
        self.old: Workflow | None = None       # the saved workflow being edited, if any
        self.draft = Workflow("")
        self.old_command: Command | None = None
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        for name, build in (("Tasks", self._tasks), ("Workflows", self._workflows), ("Commands", self._commands),
                            ("Words", self._words), ("Activity", self._activity), ("Clipboard", self._clipboard)):
            page = QWidget()
            lay = QVBoxLayout(page)
            lay.setContentsMargins(4, 14, 4, 4)
            lay.setSpacing(10)
            build(lay)
            self.tabs.addTab(page, name)
        self.tabs.currentChanged.connect(self.refresh)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 8, 16, 16)
        outer.addWidget(self.tabs)
        panel.clip.changed.connect(self.refresh)
        self.show_library()

    @Slot()
    def refresh(self):
        """Redraw the open tab, if it shows something that changes by itself."""
        if self.isVisible():
            {0: self.show_tasks, 4: self.show_activity, 5: self.show_clipboard}.get(self.tabs.currentIndex(), lambda: None)()

    def _confirm(self, question: str) -> bool:
        return QMessageBox.question(self, "SayClick", question) == QMessageBox.StandardButton.Yes

    # ------------------------------------------------------------ tasks

    def _tasks(self, lay):
        self.task_list = table("Task", "Status", name="Tasks")
        self.task_list.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.task_list.setWordWrap(True)
        self.task_list.itemDoubleClicked.connect(lambda *_: self.edit_task())
        p = self.panel
        self.pause = button("Pause", p.toggle_pause)
        self.stop = button("Stop", p.stop)
        self.retry = button("Try again", lambda: p.handle("try again"), "primary")
        self.skip = button("Skip", lambda: p.handle("skip"))
        lay.addWidget(self.task_list)
        lay.addLayout(row(button("Edit", self.edit_task), button("Move up", lambda: self.move_task(-1)),
                          button("Move down", lambda: self.move_task(1)), button("Remove", self.remove_task), None,
                          self.retry, self.skip, self.pause, self.stop, button("Clear", p.cancel_all, "quiet")))
        self.task_help = quiet("Nothing to do. Ask for several things at once, such as “Open Chrome, search for my university "
                               "website, then open VS Code”, and they'll be listed here.")
        lay.addWidget(self.task_help)

    def show_tasks(self):
        queue, chosen = self.panel.queue, self._task()
        self.task_list.clear()
        for task in queue.tasks:
            status = STATUS.get(task.status, task.status.capitalize())
            item = QTreeWidgetItem([task.text, status])
            item.setData(0, Qt.ItemDataRole.UserRole, task.ident)
            item.setToolTip(0, task.note)
            item.setToolTip(1, task.note)
            self.task_list.addTopLevelItem(item)
            if task.ident == chosen:
                self.task_list.setCurrentItem(item)
        running, blocked = self.panel.running, queue.blocked
        stuck = bool(not running and blocked and blocked.status != WAITING)
        self.pause.setText("Resume" if self.panel.agent and self.panel.agent.paused and running else "Pause")
        self.pause.setVisible(running)
        self.stop.setVisible(running)
        self.retry.setVisible(stuck)
        self.retry.setText("Continue" if stuck and blocked.status == STOPPED else "Try again")
        self.skip.setVisible(stuck)
        self.task_help.setVisible(not queue.tasks or stuck)
        if stuck:
            self.task_help.setText(blocked.note)

    def _task(self) -> int:
        item = self.task_list.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else 0

    def edit_task(self):
        task = next((t for t in self.panel.queue.pending if t.ident == self._task()), None)
        if task:
            text, ok = QInputDialog.getText(self, "Edit task", "What should I do?", text=task.text)
            if ok:
                self.panel.edit_task(task.ident, text)  # does nothing if it started meanwhile
                self.panel.refresh()

    def move_task(self, by: int):
        self.panel.queue.move(self._task(), by)
        self.panel.refresh()

    def remove_task(self):
        self.panel.queue.remove(self._task())
        self.panel.refresh()

    # ------------------------------------------------------------ workflows

    def _workflows(self, lay):
        self.workflow_list = QListWidget()
        self.workflow_list.setAccessibleName("Workflows")
        self.workflow_list.setFixedWidth(210)
        self.workflow_list.currentRowChanged.connect(self.pick_workflow)
        self.name = QLineEdit(placeholderText="Name, as you'd say it")
        self.name.setAccessibleName("Workflow name")
        self.step_list = QListWidget()
        self.step_list.setAccessibleName("Steps")
        self.step_list.setWordWrap(True)
        self.step_list.itemDoubleClicked.connect(lambda _: self.edit_step())
        self.usual = QLineEdit()
        self.usual.setAccessibleName("Usual values")
        self.usual_help = quiet("")
        self.workflow_problem = QLabel(objectName="problem", wordWrap=True)
        right = QVBoxLayout()
        right.setSpacing(10)
        right.addWidget(self.name)
        right.addWidget(self.step_list)
        right.addLayout(row(button("Add step", self.add_step), button("Edit", self.edit_step), button("Up", lambda: self.move_step(-1)),
                            button("Down", lambda: self.move_step(1)), button("Delete step", self.delete_step), None))
        right.addWidget(self.usual_help)
        right.addWidget(self.usual)
        right.addWidget(self.workflow_problem)
        self.run = button("Run", self.run_workflow)
        self.delete = button("Delete workflow", self.delete_workflow, "quiet")
        right.addLayout(row(button("Save", self.save_workflow, "primary"), self.run, None, self.delete))
        left = QVBoxLayout()
        left.addWidget(self.workflow_list)
        left.addLayout(row(button("New", lambda: self.edit_workflow(Workflow(""))),
                           button("Teach me", self.panel.start_teaching), None))
        both = QHBoxLayout()
        both.setSpacing(16)
        both.addLayout(left)
        both.addLayout(right, 1)
        lay.addLayout(both)

    def show_library(self):
        lib = self.panel.library
        self.workflow_list.blockSignals(True)
        self.workflow_list.clear()
        self.workflow_list.addItems([wf.name for wf in lib.workflows])
        self.workflow_list.setCurrentRow(lib.workflows.index(self.old) if self.old in lib.workflows else -1)
        self.workflow_list.blockSignals(False)
        self.show_draft()
        self.show_commands()
        self.show_words()

    def pick_workflow(self, index: int):
        if 0 <= index < len(self.panel.library.workflows):
            self.old = self.panel.library.workflows[index]
            self.draft = copy.deepcopy(self.old)
            self.show_draft()

    def edit_workflow(self, wf: Workflow):
        """Open a new, unsaved workflow, from Teach Mode for instance."""
        self.old, self.draft = None, wf
        self.tabs.setCurrentIndex(1)
        self.show_library()
        self.name.setFocus()

    def show_draft(self, step: int = -1):
        self.name.setText(self.draft.name)
        self.step_list.clear()
        for n, s in enumerate(self.draft.steps, 1):
            self.step_list.addItem(f"{n}.  {'Needs your help: ' if s.get('unsure') else ''}{describe_step(s)}")
        self.step_list.setCurrentRow(step)
        names = used_params(self.draft.steps)
        self.usual.setVisible(bool(names))
        self.usual_help.setVisible(bool(names))
        self.usual_help.setText(f"Usual values for {', '.join(names)}, separated by commas. Leave one empty and I'll ask each time.")
        self.usual.setText(", ".join(self.draft.params.get(n, "") for n in names) if any(self.draft.params.values()) else "")
        self.run.setVisible(self.old is not None)
        self.delete.setVisible(self.old is not None)
        self.workflow_problem.setText("")

    def _keep(self, step: int = -1):
        """Redraw after a change to the steps without losing what's typed in the other boxes."""
        self.draft.name = self.name.text()
        self._read_usual()
        self.show_draft(step)

    def _read_usual(self):
        values = [v.strip() for v in self.usual.text().split(",")]
        shown = [n for n in self.usual_help.text().split(" for ")[-1].split(", separated")[0].split(", ") if n]
        if self.usual.isVisibleTo(self):
            self.draft.params = dict(zip(shown, values + [""] * len(shown)))

    def add_step(self):
        dialog = StepDialog(self)
        if dialog.exec():
            at = self.step_list.currentRow() + 1 or len(self.draft.steps)
            self.draft.steps.insert(at, dialog.step)
            self._keep(at)

    def edit_step(self):
        at = self.step_list.currentRow()
        if at >= 0:
            dialog = StepDialog(self, self.draft.steps[at])
            if dialog.exec():
                self.draft.steps[at] = dialog.step
                self._keep(at)

    def delete_step(self):
        at = self.step_list.currentRow()
        if at >= 0:
            del self.draft.steps[at]
            self._keep(min(at, len(self.draft.steps) - 1))

    def move_step(self, by: int):
        at, steps = self.step_list.currentRow(), self.draft.steps
        if at >= 0 and 0 <= at + by < len(steps):
            steps[at], steps[at + by] = steps[at + by], steps[at]
            self._keep(at + by)

    def save_workflow(self):
        self.draft.name = self.name.text()
        self._read_usual()
        try:
            wf = copy.deepcopy(self.draft)
            self.panel.library.put_workflow(wf, self.old)
        except Invalid as e:
            return self.workflow_problem.setText(str(e))
        self.old, self.draft = wf, copy.deepcopy(wf)
        self.panel.update_names()
        self.show_library()
        self.panel.say(f"Saved. Say “{wf.name}” to run it.")

    def run_workflow(self):
        if self.old:
            self.panel.run_workflow(self.old)

    def delete_workflow(self):
        used = [c.phrase for c in self.panel.library.commands if self.old and c.workflow == self.old.name]
        also = f" Its commands go too: {', '.join(used)}." if used else ""
        if self.old and self._confirm(f"Delete “{self.old.name}”? This can't be undone.{also}"):
            self.panel.library.delete_workflow(self.old)
            self.old, self.draft = None, Workflow("")
            self.panel.update_names()
            self.show_library()

    # ------------------------------------------------------------ commands

    def _commands(self, lay):
        self.command_list = table("When I say", "Or", "Do this", name="Commands")
        self.command_list.currentItemChanged.connect(lambda *_: self.pick_command())
        self.phrase = QLineEdit(placeholderText="Start my coding setup")
        self.aliases = QLineEdit(placeholderText="Other ways to say it, separated by commas")
        self.does, self.which, self.value = QComboBox(), QComboBox(), QLineEdit()
        for do, label in DOES.items():
            self.does.addItem(label, do)
        self.does.currentIndexChanged.connect(self._command_kind)
        self.command_problem = QLabel(objectName="problem", wordWrap=True)
        form = QFormLayout()
        form.setSpacing(10)
        form.addRow("When I say", self.phrase)
        form.addRow("Or", self.aliases)
        form.addRow("Do this", self.does)
        what = QHBoxLayout()
        what.addWidget(self.which)
        what.addWidget(self.value)
        form.addRow("", what)
        lay.addWidget(self.command_list)
        lay.addLayout(form)
        lay.addWidget(self.command_problem)
        lay.addLayout(row(button("Save", self.save_command, "primary"), button("New", self.new_command), None,
                          button("Delete", self.delete_command, "quiet")))

    def _command_kind(self):
        do = self.does.currentData()
        self.which.setVisible(do == "workflow")
        self.value.setVisible(do != "workflow")
        if do != "workflow":
            self.value.setPlaceholderText(STEPS[do][2])

    def show_commands(self):
        self.which.clear()
        self.which.addItems([wf.name for wf in self.panel.library.workflows])
        self.command_list.clear()
        for c in self.panel.library.commands:
            does = f"Run “{c.workflow}”" if c.workflow else describe_step(c.action)
            self.command_list.addTopLevelItem(QTreeWidgetItem([c.phrase, ", ".join(c.aliases), does]))
        for column in range(2):
            self.command_list.resizeColumnToContents(column)
        self.new_command()

    def new_command(self):
        self.old_command = None
        self.command_list.setCurrentItem(None)
        for box in (self.phrase, self.aliases, self.value):
            box.clear()
        self.command_problem.setText("")
        self.does.setCurrentIndex(0)
        self._command_kind()

    def pick_command(self):
        at = self.command_list.indexOfTopLevelItem(self.command_list.currentItem()) if self.command_list.currentItem() else -1
        if at < 0:
            return
        c = self.old_command = self.panel.library.commands[at]
        self.phrase.setText(c.phrase)
        self.aliases.setText(", ".join(c.aliases))
        self.does.setCurrentIndex(self.does.findData("workflow" if c.workflow else c.action["do"]))
        self.which.setCurrentText(c.workflow)
        self.value.setText("" if c.workflow else c.action[STEPS[c.action["do"]][1]])
        self.command_problem.setText("")

    def save_command(self):
        do = self.does.currentData()
        action = None if do == "workflow" else {"do": do, STEPS[do][1]: self.value.text().strip()}
        try:
            self.panel.library.put_command(Command(self.phrase.text(), self.aliases.text().split(","),
                                                   self.which.currentText() if do == "workflow" else "", action), self.old_command)
        except Invalid as e:
            return self.command_problem.setText(str(e))
        self.panel.update_names()
        self.show_commands()

    def delete_command(self):
        if self.old_command and self._confirm(f"Delete the command “{self.old_command.phrase}”?"):
            self.panel.library.delete_command(self.old_command)
            self.panel.update_names()
            self.show_commands()

    # ------------------------------------------------------------ words

    def _words(self, lay):
        lay.addWidget(quiet("Words it keeps getting wrong. It swaps them in before it does anything, and listens out for them."))
        self.word_list = table("When it hears", "I mean", name="Word fixes")
        self.heard, self.meant = QLineEdit(placeholderText="It hears"), QLineEdit(placeholderText="I mean")
        self.word_problem = QLabel(objectName="problem", wordWrap=True)
        lay.addWidget(self.word_list)
        lay.addLayout(row(self.heard, self.meant, button("Add", self.add_word, "primary"),
                          button("Delete", self.delete_word, "quiet")))
        lay.addWidget(self.word_problem)

    def show_words(self):
        self.word_list.clear()
        self.word_list.addTopLevelItems([QTreeWidgetItem([a, b]) for a, b in self.panel.library.words.items()])
        self.word_list.resizeColumnToContents(0)

    def add_word(self):
        try:
            self.panel.library.put_word(self.heard.text(), self.meant.text())
        except Invalid as e:
            return self.word_problem.setText(str(e))
        self.word_problem.setText("")
        self.heard.clear()
        self.meant.clear()
        self.panel.update_names()
        self.show_words()

    def delete_word(self):
        if item := self.word_list.currentItem():
            self.panel.library.delete_word(item.text(0))
            self.panel.update_names()
            self.show_words()

    # ------------------------------------------------------------ activity

    def _activity(self, lay):
        self.show_kind = QComboBox()
        for label, kinds in (("Everything", ()), ("What you said", ("heard",)), ("What it decided", ("plan",)),
                             ("Actions", ("action", "undo")), ("Finished tasks", ("done",)), ("Failed tasks", ("failed",)),
                             ("Approvals", ("approval",)), ("Workflows", ("workflow",))):
            self.show_kind.addItem(label, kinds)
        self.show_kind.setAccessibleName("Show")
        self.show_kind.currentIndexChanged.connect(self.refresh)
        self.activity_list = table("Time", "", "What happened", name="Activity")
        self.kept = quiet("")
        lay.addLayout(row(self.show_kind, None, button("Clear", self.clear_activity, "quiet")))
        lay.addWidget(self.activity_list)
        lay.addWidget(self.kept)

    def show_activity(self):
        names = {"heard": "You", "plan": "Reason", "action": "Action", "done": "Done", "failed": "Failed",
                 "approval": "Approval", "workflow": "Workflow", "undo": "Undo", "note": "Note"}
        kinds, history = self.show_kind.currentData(), self.panel.activity
        self.activity_list.clear()
        for e in reversed(history.entries):
            if not kinds or e["kind"] in kinds:
                item = QTreeWidgetItem([time.strftime("%d %b %H:%M:%S", time.localtime(e["at"])),
                                        names.get(e["kind"], e["kind"]), e["text"].replace("\n", " ")])
                item.setToolTip(2, e["text"])
                self.activity_list.addTopLevelItem(item)
        for column in range(2):
            self.activity_list.resizeColumnToContents(column)
        self.kept.setText("Kept on this PC. Change that in Settings." if history.keep else "Forgotten when SayClick closes. "
                          "Change that in Settings.")

    def clear_activity(self):
        if self._confirm("Clear all activity history? This can't be undone."):
            self.panel.activity.clear()
            self.show_activity()

    # ------------------------------------------------------------ clipboard

    def _clipboard(self, lay):
        self.clip_switch = button("", self.switch_clipboard)
        self.clip_help = quiet("")
        self.clip_list = QListWidget()
        self.clip_list.setAccessibleName("Recent copies")
        self.result = QPlainTextEdit(readOnly=True, placeholderText="Results appear here")
        self.result.setAccessibleName("Result")
        jobs = [button(label, lambda name=name: self.clip_job(name)) for label, name in (
            ("Summarise", "summarize"), ("Rewrite", "rewrite"), ("Translate", "translate"), ("Tidy", "format"),
            ("Explain", "explain"))]
        top = row(self.clip_help, self.clip_switch)
        top.setStretch(0, 1)
        lay.addLayout(top)
        lay.addWidget(self.clip_list, 3)
        lay.addLayout(row(*jobs, None, button("Copy", self.copy_entry), button("Clear", self.panel.clip.clear, "quiet")))
        lay.addWidget(self.result, 2)
        lay.addLayout(row(button("Copy result", lambda: self.panel.clip.copy(self.result.toPlainText())), None))

    def show_clipboard(self):
        clip, at = self.panel.clip, self.clip_list.currentRow()
        self.clip_switch.setText("Turn off" if clip.on else "Turn on")
        self.clip_help.setText("Remembering what you copy until SayClick closes. Passwords and keys are left out."
                               if clip.on else "Off. SayClick only reads the clipboard when you ask it to.")
        self.clip_list.clear()
        self.clip_list.addItems([" ".join(e.split())[:140] for e in clip.entries])
        self.clip_list.setCurrentRow(min(max(at, 0), len(clip.entries) - 1))

    def switch_clipboard(self):
        on = not self.panel.clip.on
        self.panel.store.setValue("clipboard", on)
        self.panel.clip.set_on(on)
        self.show_clipboard()

    def _entry(self) -> tuple[str, str]:
        entries, at = self.panel.clip.entries, self.clip_list.currentRow()
        return (entries[at], "") if 0 <= at < len(entries) else self.panel.clip.read()

    def clip_job(self, name: str):
        extra = ""
        if name == "translate":
            extra, ok = QInputDialog.getText(self, "Translate", "Into which language?", text="Nepali")
            if not ok:
                return
        self.panel.clip_job(name, extra, *self._entry())

    def copy_entry(self):
        text, _ = self._entry()
        if text:
            self.panel.clip.copy(text)

    def show_result(self, text: str):
        self.result.setPlainText(text)
