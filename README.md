# SayClick

**Control your Windows PC by voice, in English or Nepali.** Say what you want, and Claude moves the mouse and types while you watch. Show it a routine once, and it can repeat it when you say its name.

![SayClick running a saved coding setup, working through a list of four tasks, and asking before it presses Send in WhatsApp](docs/sayclick.png)

If you've seen OpenAI's Skydive, this is the same idea for Windows, running on a Claude plan you already have. There's no API key to buy.

## What you can say

| You say | What happens |
|---|---|
| "Open Notepad and write a shopping list with milk and eggs" | Opens Notepad and types it |
| "Add bread too" | Adds it, even if the first task is still running |
| "Where do I click to change the font?" | Draws a ring around the button and leaves the clicking to you |
| "Search YouTube for Nepali songs" | Opens the results straight away, without using Claude |
| "Reply that I'll be there at 5" | Writes the reply, then asks before sending |
| "Open Chrome, search for my university website, open VS Code, then prepare my Python workspace" | Makes a list and works through it |
| "No, the other one" | Drops what it was about to do and corrects itself |
| "Start my coding setup" | Runs a workflow you saved |
| "Translate the selected text to Nepali" | Shows the translation, with a button to copy it |
| "Stop" | Stops |

While it works you can also say "pause", "continue", "try again", "skip it", "undo that", "what are you doing?" or "cancel everything". Stop, pause and undo work in Nepali too: "रोक", "पर्ख", "फिर्ता गर".

## Install

You need Windows 11, [Git](https://git-scm.com/downloads/win), [uv](https://docs.astral.sh/uv/getting-started/installation/), a microphone and a paid Claude plan.

```powershell
git clone https://github.com/Dszae/sayclick.git
cd sayclick
uv run sayclick
```

An orb appears at the top of the screen. The first time, choose **Sign in to Claude**. That opens Claude Code's own sign-in in your browser, and SayClick never sees your account details. Then press **Ctrl+Win+Z** and talk.

The first start downloads a speech model. It's about 1.6 GB if you have an NVIDIA GPU, and much smaller if you don't.

## Controls

| Key | What it does |
|---|---|
| Ctrl+Win+Z | Turn the microphone on or off |
| Esc twice, or move the mouse | Stop the task |
| F8 / F9 | Allow / refuse when it asks |

You can also say "stop", "go ahead" or "don't". To type instead of talking, choose **More**, then **Type instead**.

## Workflows

A workflow is a named list of steps, such as "open VS Code, press Ctrl+P, type the project name". Say its name to run it. There are three ways to make one:

- **Save what just happened.** Say "save that as morning setup" after a task.
- **Teach it.** Choose **More**, then **Teach me something**, and do the task yourself. Say "stop teaching" when you're done.
- **Write it.** Choose **More**, then **Tasks, workflows and history**, and add steps by hand.

![The Workflows tab, with the steps of a workflow called Coding workspace](docs/workflows.png)

Whichever you use, you check the steps before saving. The first time a workflow runs, SayClick lists its steps and asks. It asks again if you change them.

Steps name buttons and apps, so a workflow still works after a window moves. If a button was renamed, SayClick asks whether the closest match is right. If a different app is in front, it stops there. "Continue" picks up at the step that failed, and if that step may already have happened, it asks before doing it again.

Put `{project}` in a step for a part that changes. SayClick uses the usual value you saved, or asks.

The **Commands** tab gives a workflow, app, website or shortcut extra phrases, such as "work on {project}".

### What Teach Mode records

It records which controls you click, shortcuts, scrolling, and the text you add to a field. It never looks at which letter keys you press. The text is read from the field afterwards, and password, code and card fields aren't read at all. Those become a "your turn" step, where the workflow waits for you. If it can't tell what you clicked, it marks the step and you have to fix it before you can save.

## Speaking Nepali

In Settings, set **I speak** to Nepali, or to **Nepali and English** if you mix them. Whisper often takes a short Nepali sentence for Hindi, and the mixed setting corrects for that. Recognition is still weaker than in English, so **Let me correct what you heard before it runs** is worth turning on. If you change a word there, SayClick offers to remember the fix.

## How it keeps you in control

- **It checks the real button.** Before each click, SayClick asks Windows what's under the pointer. If it's Send, Delete, Buy or something similar, it asks you first. This is ordinary code outside the AI, so text on a web page can't talk it out of asking.
- **It asks before Enter can submit a web form.** Search boxes and address bars are the exception.
- **It stays away from passwords.** It won't type into password, code or card fields that it can identify, and it won't look at the screen while a common password manager is open.
- **Audio stays on your PC.** Speech is turned into text locally with Whisper.
- **Claude gets one tool:** the screen, mouse and keyboard. It has no direct access to your files or command line.
- **It stops if another app comes to the front** when it didn't expect one.
- **Undo is checked.** SayClick can undo typing, checkboxes, and opening or switching apps. It looks again afterwards and only says "undone" if it is. Anything you had to approve can't be undone this way.
- **You decide what's kept.** Activity history is forgotten when SayClick closes unless you choose to keep it, and it never includes what was typed. Clipboard history is off until you turn it on, stays in memory, and skips anything that looks like a password. You can also turn screenshots off, and Claude then works from the names of buttons and the text in windows.

A green dot on the orb means the microphone is on.

Workflows, commands and word fixes are in `%APPDATA%\SayClick\library.json`.

## How it works

1. A small speech detector notices when you stop talking, and Whisper turns the audio into text on your PC.
2. Simple requests such as "open Chrome", "scroll down" or "volume up" run immediately.
3. Anything else goes to Claude with a screenshot, the name of the app in front, and where the keyboard focus is. Claude answers with a list of actions, such as click "Save", type this, press Enter.
4. SayClick checks each action, runs it, and sends back a new screenshot until the task is done.

Each trip to Claude takes roughly 1.5 to 2 seconds, so a task across five screens takes 10 seconds or more. `timing.log` records how long each step took, without anything you said or typed.

## Limits

- Screenshots of your main display go to Anthropic while a task runs. Close anything private first.
- While the microphone is on, the text of what it hears can go to Claude. Turn it off during calls and videos, because it can't tell your voice from someone else's.
- It sees still screenshots, not live video.
- The button check reads labels, in English and a little Nepali. It can miss icons with no name. For anything sensitive, turn on **Ask before every click and keystroke** in Settings.
- Apps that draw their own controls, such as Premiere Pro and After Effects, share few names with Windows. Claude works from the picture there, and Teach Mode can't record much.
- Teach Mode can't read text typed in a terminal or in apps that don't share it.
- It can't tell when Claude is wrong about having finished. Check anything that matters.
- It works on the main display only, and can't control apps that run as administrator.
- It counts toward your Claude plan's normal limits.

## Using your Claude plan

SayClick runs through Claude Code with your own sign-in, for your own use on your own PC. Anthropic doesn't allow apps to offer claude.ai sign-in to other people, so anyone building a product from this code should switch it to API keys.

SayClick is an independent project. It isn't made or endorsed by Anthropic or OpenAI.

## Development

```powershell
uv run pytest
```

This doesn't touch your mouse and never contacts the real Claude. A second set of tests uses the real mouse and keyboard. It waits until you've left the PC alone for 20 seconds, and skips itself if you don't:

```powershell
uv run pytest tests/test_desktop.py --desktop
```

| File | What's in it |
|---|---|
| `sayclick/app.py` | The orb, hotkeys, approvals and on-screen rings |
| `sayclick/library.py` | The window with tasks, workflows, commands, activity and clipboard |
| `sayclick/agent.py` | The conversation with Claude, and running its actions |
| `sayclick/safety.py` | Which actions need your OK |
| `sayclick/screen.py` | Screenshots, mouse, keyboard, windows and finding controls |
| `sayclick/apps.py` | Notes on common apps for Claude |
| `sayclick/conversation.py` | Control words, corrections, splitting requests into tasks |
| `sayclick/tasks.py`, `workflows.py` | The task queue, and saved workflows and commands |
| `sayclick/teach.py` | Teach Mode |
| `sayclick/recovery.py` | Undo |
| `sayclick/clipboard.py`, `history.py`, `store.py` | Clipboard, activity, and files on disk |
| `sayclick/voice.py` | Microphone and speech recognition |

[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) explains how the parts fit together.

Bug reports are most useful with your Windows version, what you said, and the matching lines from `timing.log`.

## License

[MIT](LICENSE)
