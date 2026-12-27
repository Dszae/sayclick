# Swarhasta

*Swar* (स्वर) is voice and *hasta* (हस्त) is hand.

Tell your Windows PC what to do, by voice or text. Swarhasta looks at your screen through Claude, then clicks and types for you while you watch.

## Start

You need Windows 11, [uv](https://docs.astral.sh/uv/), a microphone and a paid Claude plan. An NVIDIA GPU makes speech recognition faster but isn't required. The first start downloads the speech model, which is about 1.6 GB with a GPU.

```powershell
uv run swarhasta
```

An orb appears at the top of the screen. The first time, it shows a "Sign in to Claude" button. That runs Claude Code's own sign-in in your browser. Swarhasta never sees your account details.

There's no API key and no extra bill. Swarhasta works through Claude Code on your own Claude plan, so it counts toward the same limits as your other Claude use. If a task uses too much of your limit, pick Sonnet and the Fast pace in Settings.

This is for your own use on your own PC. Anthropic doesn't allow apps to offer claude.ai sign-in to other people, so sharing Swarhasta with others would mean switching it to paid API keys.

| Key | What it does |
|---|---|
| Ctrl+Space | Turn the microphone on or off |
| Esc twice | Stop the task |
| F8 / F9 | Allow / refuse, while Swarhasta is asking |

The microphone stays on between requests, so you can keep talking, add to a request or change it while Swarhasta works. It turns itself off after 90 seconds of quiet when nothing is running. Saying "stop" or moving the mouse also stops the task, and "go ahead" or "don't" answers a question.

To type, choose More, then "Type instead". Ask "where do I click to…" and Swarhasta draws a ring on the screen instead of doing it for you.

## What it does differently

- Before a click, it asks Windows what control is under the pointer. If that's a Send, Delete, Buy or similar button, Swarhasta asks you first. This check is ordinary code, so text on a web page can't talk it out of asking.
- It won't type into password fields, and it won't look at the screen while a password manager window is open.
- It stops typing if another window takes focus.
- It can read button names and positions from Windows directly, which is quicker than working from pixels.
- Speech is transcribed on your PC with Whisper, on the NVIDIA GPU if there is one.
- Claude gets one tool, for the screen, mouse and keyboard. It has no direct shell or file access.

## If it feels slow

`timing.log` in this folder records when each step started and finished. It has no spoken or typed text in it.

Simple requests such as "open Chrome", "open YouTube", "scroll down", "volume up" or "search Google for..." run without Claude, so they're close to instant. Anything else needs at least one trip to Claude, which takes 1.5 to 2 seconds.

## Limits

- Screenshots of the main display go to Anthropic while a task runs. Don't leave private things open.
- While the microphone is on, the text of everything it hears goes to Claude, which ignores talk that isn't meant for it. Sound from videos or calls counts too, so turn the microphone off during those.
- It sees still screenshots, one after each group of actions. It doesn't watch live video.
- The button check goes by the label. An icon with no name, or a label in a language it doesn't know (it covers English and a few Nepali words), relies on Claude to ask. Turn on "Ask before every click and keystroke" for anything sensitive.
- Main display only.
- Windows blocks it from controlling apps that run as administrator.
- A task pauses after 60 steps.

## Tests

```powershell
uv run pytest
```

```powershell
uv run pytest tests/test_desktop.py --desktop
```

The second one uses the real mouse and keyboard for about 10 seconds, so keep your hands off. It skips itself if you're using the PC.
