# SayClick

**Control your Windows PC by voice.** Say what you want, and Claude moves the mouse and types while you watch.

![SayClick's orb listening, typing a shopping list, and asking before it presses Send in WhatsApp](docs/sayclick.png)

If you've seen OpenAI's Skydive, this is the same idea for Windows, running on a Claude plan you already have. There's no API key to buy.

## What you can say

| You say | What happens |
|---|---|
| "Open Notepad and write a shopping list with milk and eggs" | Opens Notepad and types it |
| "Add bread too" | Adds it, even if the first task is still running |
| "Where do I click to change the font?" | Draws a ring around the button and leaves the clicking to you |
| "Search YouTube for Nepali songs" | Opens the results straight away, without using Claude |
| "Reply that I'll be there at 5" | Writes the reply, then asks before sending |
| "Stop" | Stops |

## Install

You need Windows 11, [Git](https://git-scm.com/downloads/win), [uv](https://docs.astral.sh/uv/getting-started/installation/), a microphone and a paid Claude plan.

```powershell
git clone https://github.com/Dszae/sayclick.git
cd sayclick
uv run sayclick
```

An orb appears at the top of the screen. The first time, choose **Sign in to Claude**. That opens Claude Code's own sign-in in your browser, and SayClick never sees your account details. Then press **Ctrl+Space** and talk.

The first start downloads a speech model. It's about 1.6 GB if you have an NVIDIA GPU, and much smaller if you don't.

## Controls

| Key | What it does |
|---|---|
| Ctrl+Space | Turn the microphone on or off |
| Esc twice, or move the mouse | Stop the task |
| F8 / F9 | Allow / refuse when it asks |

You can also say "stop", "go ahead" or "don't". To type instead of talking, choose **More**, then **Type instead**.

## How it keeps you in control

- **It checks the real button.** Before each click, SayClick asks Windows what's under the pointer. If it's Send, Delete, Buy or something similar, it asks you first. This is ordinary code outside the AI, so text on a web page can't talk it out of asking.
- **It stays away from passwords.** It won't type into password fields Windows identifies, and it won't look at the screen while a common password manager is open.
- **Audio stays on your PC.** Speech is turned into text locally with Whisper.
- **Claude gets one tool:** the screen, mouse and keyboard. It has no direct access to your files or command line.
- **It stops typing if another window takes focus.**

## How it works

1. A small speech detector notices when you stop talking, and Whisper turns the audio into text on your PC.
2. Simple requests such as "open Chrome", "scroll down" or "volume up" run immediately.
3. Anything else goes to Claude with a screenshot. Claude answers with a list of actions, such as click here, type this, press Enter.
4. SayClick checks each action, runs it, and sends back a new screenshot until the task is done.

Each trip to Claude takes roughly 1.5 to 2 seconds, so a task across five screens takes 10 seconds or more. `timing.log` records how long each step took, without anything you said or typed.

## Limits

- Screenshots of your main display go to Anthropic while a task runs. Close anything private first.
- While the microphone is on, the text of what it hears can go to Claude. Turn it off during calls and videos, because it can't tell your voice from someone else's.
- It sees still screenshots, not live video.
- The button check reads labels, in English and a little Nepali. It can miss icons with no name. For anything sensitive, turn on **Ask before every click and keystroke** in Settings.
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
| `sayclick/agent.py` | The conversation with Claude, and running its actions |
| `sayclick/safety.py` | Which actions need your OK |
| `sayclick/screen.py` | Screenshots, mouse, keyboard and windows |
| `sayclick/voice.py` | Microphone and speech recognition |

Bug reports are most useful with your Windows version, what you said, and the matching lines from `timing.log`.

## License

[MIT](LICENSE)
