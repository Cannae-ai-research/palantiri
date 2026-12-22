<p align="center">
  <img src=".github/palantiri.png" width="760" alt="Palantiri in Live: the main window with its glass orb, and the Live bar at the top of the screen answering out loud">
</p>

<h1 align="center">Palantiri</h1>

<p align="center">
  <b>You speak, it does.</b><br>
  An open-source voice and screen agent for macOS, by Cannae ai.
</p>

<p align="center">
  <a href="https://github.com/Cannae-ai-research/palantiri/releases/latest"><b>Download for Mac</b></a><br>
  <sub>Apple silicon (M1 or newer), macOS 14 or later. Signed and notarized by Apple.</sub>
</p>

Say or type what you want done. Palantiri looks at your screen, plans the steps with
the AI model you choose, and clicks and types for you.

## What it does

- **Live.** Press ⌃Space and talk. Palantiri listens, sees your screen, answers out
  loud and acts while you're speaking, from a small bar at the top of the screen.
- **Text.** Type a request instead, with any model you've connected.
- **Four modes.**
  - *Dry run* plans and shows the steps, and clicks nothing.
  - *Action* does it right in front of you, then hands your pointer back.
  - *Background* works without moving your pointer or bringing apps forward.
  - *Guide* explains and points, and you do the clicking.
- **Your choice of model.** Anthropic, OpenAI, Google Gemini, OpenRouter, DeepSeek,
  Vercel AI Gateway, Azure OpenAI, Microsoft Foundry and AWS Bedrock, or the
  Claude Code, Codex or Pi you already use.

## Staying in control

- **It asks first.** By default, Palantiri checks with you before risky steps such as
  sending, deleting, paying or typing a password.
- **Stop any time.** Press Esc twice to stop everything, or just move your mouse.
- **No telemetry.** Palantiri doesn't track you. While it works, your screen, voice
  and requests go to the model provider you chose, and Private mode limits what it
  sees to a single app.
- **Your keys stay on your Mac,** in a file only your account can read. Each one is
  sent only to its own provider.

AI models make mistakes. Try Dry run first, and keep an eye on it when it matters.

## Get started

1. Download the DMG from [Releases](https://github.com/Cannae-ai-research/palantiri/releases/latest)
   and drag Palantiri to Applications.
2. Open it. Setup helps you connect a model and allow the macOS permissions it needs:
   Screen Recording, Accessibility, Input Monitoring and the microphone.
3. Press ⌃Space and say what you want, or type it.

New versions arrive inside the app, and every update is checked against our signature
before it installs.

## Build it yourself

You need an Apple silicon Mac, the Command Line Tools (`xcode-select --install`) and
[uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/Cannae-ai-research/palantiri.git
cd palantiri
app/scripts/bundle.sh
open app/build/Palantiri.app
```

The first build downloads Python, the brain's libraries and Sparkle (the updater).

| Folder | What's inside |
|---|---|
| [`app/`](app) | The Mac app, in Swift: the interface, screen capture, clicking and typing |
| [`brain/`](brain) | The brain, in Python: models, Live, planning, safety checks and speech |

Run the tests:

```bash
cd brain && uv venv && uv pip install -e ".[dev,all]" && .venv/bin/pytest -q
cd ../app && scripts/build.sh debug core tests && .build/swiftc-debug/palantiri-tests
```

## License

[MIT](LICENSE) © 2026 Cannae ai. Updates use [Sparkle](https://sparkle-project.org) (MIT).
Provider names and logos belong to their owners.
