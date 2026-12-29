# How SayClick 2.0 is put together

Written before the 2.0 work started and kept up to date since.

## What was there

Version 0.1 had one path to the mouse and keyboard: `Agent._act` takes a batch of actions from Claude, `safety.review` looks at the real control under the pointer, the user is asked if needed, and `perform` does it. That path was sound, so 2.0 extends it instead of adding a second one.

## Rules the design follows

1. **One path to the PC.** Workflows, personal commands, retries and undo all run on the agent's action thread and pass the same safety check as Claude's own actions.
2. **Workflows name controls, not pixels.** A step says "click the button called Save in notepad.exe". SayClick looks the control up when the step runs. If the control is gone or there are several, it asks or stops.
3. **The queue, the conversation rules and the workflow model know nothing about Qt or Windows**, so they can be tested without either.
4. **Files are JSON.** There are a few dozen workflows at most and one writer. A database would add work and no benefit.

## Modules

| File | Job |
|---|---|
| `app.py` | Orb, hotkeys, approvals, and deciding what runs next |
| `library.py` | The window with Queue, Workflows, Commands, Teach, Activity and Clipboard |
| `agent.py` | The chat with Claude, and running actions and workflow steps |
| `safety.py` | Which actions need approval. No model output can change it |
| `screen.py` | Capture, input, windows, and finding controls through UI Automation |
| `apps.py` | Notes about common apps, given to Claude when that app is in front |
| `conversation.py` | Stop, pause, undo, corrections, splitting a request into tasks |
| `tasks.py` | The task queue |
| `workflows.py` | Workflows, personal commands and word fixes, with their storage |
| `teach.py` | Turning a demonstration into workflow steps |
| `recovery.py` | What can be undone, how, and checking that it was |
| `clipboard.py` | Clipboard history, off unless switched on |
| `history.py` | The activity list |
| `voice.py` | Microphone, Whisper, languages |
| `store.py` | Where files live, safe writes, spotting secrets |

## Path of a request

```
microphone -> voice -> word fixes -> (optional check by the user)
  -> conversation.understand
       control word   -> stop / pause / undo / retry / explain, at once
       command, workflow -> queue
       anything else  -> split into tasks -> queue
  -> one task at a time on a worker thread
       workflow -> Agent.run_steps
       other    -> Agent.run -> instant() or Claude
  -> every action: find target -> safety.review -> approval -> perform -> record for undo
```

## Threads

The UI thread never waits for Windows, Whisper or Claude. Each task has a worker thread. Actions run on the agent's single "hands" thread, which owns the UI Automation session. Stop and pause are events that thread checks before every action and between typed characters.
