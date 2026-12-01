# Video Record

Record narrated product demos for web apps with **Playwright**, **edge-tts**, and **FFmpeg**—without audio/video drift.

Instead of guessing how long to pause on each screen, this tool:
1. Generates each voiceover clip first and measures its exact length.
2. Drives your web app in Chromium and holds each step for that exact length.
3. Mixes the audio at the exact recorded timestamps and burns in subtitles into `final_demo.mp4`.

---

## Quick Start

### 1. Enter the dev environment

Everything (`python3`, `playwright`, Chromium, `edge-tts`, `ffmpeg`, and the `record-demo` command) is set up in [`devenv.nix`](devenv.nix):

```bash
devenv shell
```

### 2. Try the included sample demo

Start a local server for the sample app in one terminal:

```bash
python3 -m http.server 8765 --bind 127.0.0.1 --directory examples
```

In another terminal (inside `devenv shell`), run the demo recorder:

```bash
record-demo
```

Or run the script directly:

```bash
python3 record_demo.py
```

When it finishes, open `demo_output/final_demo.mp4` to watch the narrated video with subtitles.

> **Tip:** To run in a single command that stops the sample server automatically when done:
> ```bash
> python3 -m http.server 8765 --bind 127.0.0.1 --directory examples >/dev/null 2>&1 &
> SERVER_PID=$!
> trap "kill $SERVER_PID 2>/dev/null || true" EXIT
> sleep 0.5
> python3 record_demo.py
> ```

---

## Writing Your Own Storyboard

You do not need to edit `record_demo.py` for a new demo. Just edit [`storyboard.json`](storyboard.json) (or pass `--storyboard my_demo.json`).

### Minimal Example

```json
{
  "title": "Login Walkthrough",
  "voice": "en-US-AndrewNeural",
  "rate": "+0%",
  "viewport": { "width": 1280, "height": 720 },
  "pad_seconds": 0.5,
  "tail_seconds": 0.75,
  "subtitles": true,
  "scenes": [
    {
      "id": "01_open",
      "text": "First, we open the sign-in page.",
      "narration_timing": "after_actions",
      "actions": [
        { "type": "goto", "url": "http://localhost:3000/login" }
      ]
    },
    {
      "id": "02_login",
      "text": "Next, we enter our email and submit the form.",
      "narration_timing": "before_actions",
      "actions": [
        { "type": "fill", "selector": "#email", "value": "alex@example.com" },
        { "type": "click", "selector": "button[type='submit']" },
        { "type": "wait_for", "selector": "[data-testid='dashboard']" }
      ]
    }
  ]
}
```

### Top-Level Settings

| Field | Default | What it does |
| --- | --- | --- |
| `title` | filename | Name shown in logs and `timeline.json`. |
| `lang` | none | Optional default language code (e.g. `"en"`, `"uk"`). Selects default voice, browser locale, and localized scene text. |
| `locale` | from `lang` | Optional Playwright browser locale override (e.g. `"uk-UA"`, `"en-US"`). |
| `voice` | `"en-US-AndrewNeural"` | Voice used by `edge-tts` (browse voices with `edge-tts --list-voices` or `python3 -m edge_tts --list-voices`). |
| `voices` | `{}` | Optional map of language codes to `edge-tts` voice names (e.g. `{"en": "en-US-AndrewNeural", "uk": "uk-UA-OstapNeural"}`). |
| `rate` | `"+0%"` | Speaking speed (for example `"+10%"` or `"-5%"`). |
| `viewport` | `1280x720` | Browser and output video size (`{"width": 1280, "height": 720}`). |
| `pad_seconds` | `0.5` | Extra pause (in seconds) after each scene's narration. |
| `tail_seconds` | `0.75` | Extra pause at the very end of the video so it does not cut off abruptly. |
| `subtitles` | `true` | Burn subtitles into the video (`false` turns them off). |
| `scenes` | required | Ordered list of scenes to record. |

### Scene Settings

| Field | Required | What it does |
| --- | --- | --- |
| `id` | Yes | Unique, filename-safe ID (letters, numbers, `_`, `-`, `.`), e.g. `"01_open"`. |
| `text` | Yes | Spoken narration and subtitle text—either a string or a per-language object (e.g. `{"en": "...", "uk": "..."}`). |
| `actions` | No | List of browser actions to run for this scene (default `[]`). |
| `narration_timing` | No | `"after_actions"` (default): run actions first, then speak while holding the result.<br>`"before_actions"`: start speaking as the actions begin (great for typing or clicking). |
| `pad_seconds` | No | Override the global pause after this specific scene. |

### Supported Actions

| Action | Example | What it does |
| --- | --- | --- |
| `goto` | `{ "type": "goto", "url": "http://localhost:3000", "wait_until": "networkidle" }` | Open a URL (`wait_until` is optional, default `"networkidle"`). |
| `click` | `{ "type": "click", "selector": "button[data-testid='create-item']" }` | Click an element (optional `timeout_ms`). |
| `fill` | `{ "type": "fill", "selector": "#item-input", "value": "Buy milk" }` | Set an input's value right away. |
| `type` | `{ "type": "type", "selector": "#search", "text": "status", "delay_ms": 50 }` | Type character by character (great for demos). |
| `press` | `{ "type": "press", "selector": "#search", "key": "Enter" }` | Press a keyboard key on an element. |
| `hover` | `{ "type": "hover", "selector": ".menu-trigger" }` | Move the mouse over an element. |
| `wait_for` | `{ "type": "wait_for", "selector": ".toast", "state": "visible" }` | Wait for an element (`state`: `visible`, `attached`, `hidden`, `detached`; optional `timeout_ms`). |
| `sleep` | `{ "type": "sleep", "seconds": 1.0 }` | Pause between two actions inside the same scene. |
| `scroll` | `{ "type": "scroll", "selector": "#pricing" }` or `{ "type": "scroll", "x": 0, "y": 600 }` | Scroll an element into view or scroll to coordinates. |
| `evaluate` | `{ "type": "evaluate", "expression": "window.localStorage.clear()" }` | Run JavaScript in the page. |

---

## Common Commands & Examples

### Check your storyboard without recording

```bash
python3 record_demo.py --dry-run
```

### Use a custom storyboard and output file

```bash
python3 record_demo.py \
  --storyboard storyboards/checkout.json \
  --out-dir out_checkout \
  --output releases/checkout_demo.mp4
```

### Choose language or voice (`--lang` / `--voice`)

```bash
# Switch a multi-language storyboard (or override default voice/locale) to Ukrainian
python3 record_demo.py --storyboard storyboards/fast_com.json --lang uk --out-dir demo_output/fast_com_uk

# Override with a specific voice (e.g. Ukrainian female voice)
python3 record_demo.py --storyboard storyboards/fast_com.json --lang uk --voice uk-UA-PolinaNeural
```

### Split voice generation from browser recording

Useful if you are tweaking selectors and do not want to re-download TTS audio on every run (or when running TTS outside a network-restricted sandbox):

```bash
# Step 1: Generate MP3s only (uses network)
python3 record_demo.py --tts-only

# Step 2: Record browser + mux video using existing MP3s (no TTS network calls)
python3 record_demo.py --skip-tts
```

### Test offline without internet (silent audio)

Generates silent placeholder MP3s with `ffmpeg` so you can verify browser actions and timing offline or in CI:

```bash
python3 record_demo.py --tts-engine silent
```

### Watch the browser while recording

```bash
python3 record_demo.py --headed
```

### Turn off burned-in subtitles

```bash
python3 record_demo.py --no-subtitles
```

### Extract screenshots (1 per second) for visual QA

```bash
python3 record_demo.py --extract-frames
```

### Increase retries if `edge-tts` is flaky

Microsoft's public `edge-tts` endpoint occasionally drops requests; `record_demo.py` automatically retries up to 6 times (`--tts-retries 6`) and spaces requests slightly. You can raise or lower this:

```bash
python3 record_demo.py --tts-retries 10
```

---

## Generated Files

By default, everything is written to `demo_output/`:

- `final_demo.mp4` — Final H.264 + AAC video with synced voiceover (and burned-in captions unless disabled).
- `captions.srt` — Subtitle file matching the exact recorded timestamps.
- `timeline.json` — Exact start/end times and audio durations for every scene (handy for debugging sync).
- `<scene_id>.mp3` — Individual voiceover clips per scene.
- `narration.m4a` — Combined audio track with exact silence spacing.
- `frames/frame_0001.jpg`, ... — 1 fps screenshots (only when `--extract-frames` is used).

---

## Using with an AI Coding Agent (`agy`)

Point `agy` at your running app and ask it to update `storyboard.json` and visually check the result:

> "Start our local dev server on port 3000. Inspect the selectors in `src/`, update `storyboard.json` to walk through the login and item-creation flow with short, clear narration, then run `python3 record_demo.py --extract-frames`. Check `demo_output/timeline.json` and inspect the frames in `demo_output/frames/` to verify the UI and captions look clean."
