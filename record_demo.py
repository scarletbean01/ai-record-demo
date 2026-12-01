#!/usr/bin/env python3
"""Drift-free Pattern A (audio-first) Playwright + edge-tts + ffmpeg demo recorder."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
DEFAULT_VOICE = "en-US-AndrewNeural"
DEFAULT_RATE = "+0%"
DEFAULT_VIEWPORT = {"width": 1280, "height": 720}
# Built-in --lang defaults: normalized code -> (edge-tts voice, browser locale)
LANG_DEFAULTS: dict[str, tuple[str, str]] = {
    "en": ("en-US-AndrewNeural", "en-US"),
    "en-us": ("en-US-AndrewNeural", "en-US"),
    "en-gb": ("en-GB-RyanNeural", "en-GB"),
    "uk": ("uk-UA-OstapNeural", "uk-UA"),
    "uk-ua": ("uk-UA-OstapNeural", "uk-UA"),
    "de": ("de-DE-ConradNeural", "de-DE"),
    "de-de": ("de-DE-ConradNeural", "de-DE"),
    "fr": ("fr-FR-HenriNeural", "fr-FR"),
    "fr-fr": ("fr-FR-HenriNeural", "fr-FR"),
    "es": ("es-ES-AlvaroNeural", "es-ES"),
    "es-es": ("es-ES-AlvaroNeural", "es-ES"),
    "pl": ("pl-PL-MarekNeural", "pl-PL"),
    "pl-pl": ("pl-PL-MarekNeural", "pl-PL"),
    "it": ("it-IT-DiegoNeural", "it-IT"),
    "it-it": ("it-IT-DiegoNeural", "it-IT"),
    "pt": ("pt-BR-AntonioNeural", "pt-BR"),
    "pt-br": ("pt-BR-AntonioNeural", "pt-BR"),
    "ja": ("ja-JP-KeitaNeural", "ja-JP"),
    "ja-jp": ("ja-JP-KeitaNeural", "ja-JP"),
}
SUBTITLE_STYLE = (
    "FontSize=20,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
    "BorderStyle=3,Outline=1,Shadow=0,MarginV=24"
)
VALID_TIMINGS = ("after_actions", "before_actions")
VALID_WAIT_STATES = ("attached", "detached", "visible", "hidden")


def _normalize_lang(code: str) -> str:
    """Normalize a language tag (e.g. 'uk_UA' -> 'uk-ua')."""
    return code.strip().replace("_", "-").lower()


def _lookup_lang_map(mapping: dict[str, Any], lang: str) -> Any | None:
    """Look up a language key in a normalized dict, falling back to base subtag."""
    norm = _normalize_lang(lang)
    if norm in mapping:
        return mapping[norm]
    base = norm.split("-", 1)[0]
    return mapping.get(base)


@dataclass
class SceneSpec:
    """Validated storyboard scene definition."""

    id: str
    text: str
    actions: list[dict[str, Any]] = field(default_factory=list)
    narration_timing: str = "after_actions"
    pad_seconds: float | None = None


@dataclass
class Storyboard:
    """Validated top-level storyboard configuration."""

    title: str
    voice: str
    rate: str
    viewport: dict[str, int]
    pad_seconds: float
    tail_seconds: float
    subtitles: bool
    scenes: list[SceneSpec]
    lang: str | None = None
    locale: str | None = None


@dataclass
class SceneTiming:
    """Measured runtime timing for a single scene."""

    id: str
    text: str
    audio_path: str
    audio_duration: float
    pad_seconds: float
    narration_timing: str
    raw_start: float
    start: float
    end: float


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line flags for the recording pipeline."""
    parser = argparse.ArgumentParser(
        description="Record a synchronized web demo using Playwright, edge-tts, and ffmpeg.",
    )
    parser.add_argument(
        "--storyboard",
        type=Path,
        default=Path("storyboard.json"),
        help="Path to the storyboard JSON file (default: storyboard.json).",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("demo_output"),
        help="Directory for intermediate clips and outputs (default: demo_output).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Final MP4 output path (default: <out-dir>/final_demo.mp4).",
    )
    parser.add_argument(
        "--lang",
        type=str,
        default=None,
        help="Language code override (e.g. 'en', 'uk', 'uk-UA') for default voice, localized scene text, and browser locale.",
    )
    parser.add_argument(
        "--voice",
        type=str,
        default=None,
        help="Explicit edge-tts voice override (e.g. 'uk-UA-PolinaNeural'); takes precedence over --lang and storyboard voice.",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Launch Chromium in headed mode instead of headless.",
    )
    parser.add_argument(
        "--no-subtitles",
        action="store_true",
        help="Skip burning captions.srt into the final MP4.",
    )
    parser.add_argument(
        "--extract-frames",
        action="store_true",
        help="Extract 1 fps JPEG frames into <out-dir>/frames/frame_%%%%04d.jpg.",
    )
    parser.add_argument(
        "--tts-only",
        action="store_true",
        help="Synthesize narration MP3 clips and exit without recording.",
    )
    parser.add_argument(
        "--skip-tts",
        action="store_true",
        help="Reuse existing <out-dir>/<scene_id>.mp3 clips instead of calling edge-tts.",
    )
    parser.add_argument(
        "--tts-retries",
        type=int,
        default=6,
        help="Maximum retry attempts per scene for transient edge-tts failures (default: 6).",
    )
    parser.add_argument(
        "--tts-engine",
        choices=("edge", "silent"),
        default="edge",
        help="TTS engine: 'edge' (Microsoft neural TTS) or 'silent' (ffmpeg offline stub).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate storyboard schema and print planned scenes without executing.",
    )
    return parser.parse_args(argv)


def _validate_action(scene_id: str, idx: int, action: Any) -> dict[str, Any]:
    """Validate a single declarative browser action."""
    if not isinstance(action, dict) or not isinstance(action.get("type"), str):
        raise ValueError(f"Scene '{scene_id}' action #{idx} must be an object with a string 'type'.")

    atype = action["type"]
    required_keys: dict[str, tuple[str, ...]] = {
        "goto": ("url",),
        "click": ("selector",),
        "fill": ("selector", "value"),
        "type": ("selector", "text"),
        "press": ("selector", "key"),
        "hover": ("selector",),
        "wait_for": ("selector",),
        "sleep": ("seconds",),
        "scroll": (),
        "evaluate": ("expression",),
    }
    if atype not in required_keys:
        supported = ", ".join(sorted(required_keys))
        raise ValueError(f"Scene '{scene_id}' action #{idx} has unknown type '{atype}'. Supported: {supported}")

    for key in required_keys[atype]:
        if key not in action:
            raise ValueError(f"Scene '{scene_id}' action #{idx} ('{atype}') missing required key '{key}'.")

    if atype == "wait_for" and "state" in action and action["state"] not in VALID_WAIT_STATES:
        raise ValueError(
            f"Scene '{scene_id}' action #{idx} ('wait_for') invalid state '{action['state']}'. "
            f"Valid: {VALID_WAIT_STATES}"
        )
    if atype == "scroll" and "selector" not in action and "x" not in action and "y" not in action:
        raise ValueError(f"Scene '{scene_id}' action #{idx} ('scroll') needs 'selector' or 'x'/'y'.")

    return action


def _resolve_scene_text(scene_id: str, raw_text: Any, effective_lang: str | None) -> str:
    """Resolve scene narration text from a string or per-language mapping."""
    if isinstance(raw_text, str):
        if not raw_text.strip():
            raise ValueError(f"Scene '{scene_id}' 'text' must be a non-empty string.")
        return raw_text.strip()

    if isinstance(raw_text, dict) and raw_text:
        normalized_texts: dict[str, str] = {}
        for k, v in raw_text.items():
            if not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip():
                raise ValueError(
                    f"Scene '{scene_id}' 'text' language map must map non-empty language codes to non-empty strings."
                )
            normalized_texts[_normalize_lang(k)] = v.strip()

        if effective_lang is not None:
            matched = _lookup_lang_map(normalized_texts, effective_lang)
            if matched is None:
                available = ", ".join(sorted(normalized_texts))
                raise ValueError(
                    f"Scene '{scene_id}' has no text for language '{effective_lang}'. Available: {available}"
                )
            return matched

        if "en" in normalized_texts:
            return normalized_texts["en"]
        if len(normalized_texts) == 1:
            return next(iter(normalized_texts.values()))
        available = ", ".join(sorted(normalized_texts))
        raise ValueError(
            f"Scene '{scene_id}' has multiple language texts ({available}); specify --lang to choose one."
        )

    raise ValueError(f"Scene '{scene_id}' 'text' must be a non-empty string or language map.")


def load_storyboard(
    path: Path,
    lang_override: str | None = None,
    voice_override: str | None = None,
) -> Storyboard:
    """Load and validate a storyboard JSON file."""
    if not path.is_file():
        raise FileNotFoundError(f"Storyboard file not found: {path}")

    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Storyboard root must be a JSON object.")

    raw_scenes = raw.get("scenes")
    if not isinstance(raw_scenes, list) or not raw_scenes:
        raise ValueError("Storyboard 'scenes' must be a non-empty list.")

    raw_lang = raw.get("lang")
    if raw_lang is not None and (not isinstance(raw_lang, str) or not raw_lang.strip()):
        raise ValueError("Storyboard 'lang' must be a non-empty string if provided.")
    storyboard_lang = raw_lang.strip() if isinstance(raw_lang, str) else None

    raw_locale = raw.get("locale")
    if raw_locale is not None and (not isinstance(raw_locale, str) or not raw_locale.strip()):
        raise ValueError("Storyboard 'locale' must be a non-empty string if provided.")
    storyboard_locale = raw_locale.strip() if isinstance(raw_locale, str) else None

    raw_voices = raw.get("voices", {})
    if not isinstance(raw_voices, dict):
        raise ValueError("Storyboard 'voices' must be an object mapping language codes to voice names.")
    voices_map: dict[str, str] = {}
    for k, v in raw_voices.items():
        if not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip():
            raise ValueError("Storyboard 'voices' must map non-empty language codes to non-empty voice names.")
        voices_map[_normalize_lang(k)] = v.strip()

    lang_clean = lang_override.strip() if isinstance(lang_override, str) and lang_override.strip() else None
    voice_clean = voice_override.strip() if isinstance(voice_override, str) and voice_override.strip() else None
    effective_lang = lang_clean if lang_clean is not None else storyboard_lang

    default_entry = _lookup_lang_map(LANG_DEFAULTS, effective_lang) if effective_lang else None
    if voice_clean is not None:
        resolved_voice = voice_clean
    elif lang_clean is not None:
        mapped_voice = _lookup_lang_map(voices_map, lang_clean)
        if mapped_voice is not None:
            resolved_voice = mapped_voice
        elif default_entry is not None:
            resolved_voice = default_entry[0]
        else:
            short_langs = ", ".join(sorted({k.split("-", 1)[0] for k in LANG_DEFAULTS}))
            raise ValueError(
                f"Unknown language '{lang_clean}'. Built-in languages: {short_langs}. "
                "Use --voice <voice_name> or define it in storyboard 'voices'."
            )
    else:
        mapped_voice = _lookup_lang_map(voices_map, effective_lang) if effective_lang else None
        if mapped_voice is not None:
            resolved_voice = mapped_voice
        elif "voice" in raw and isinstance(raw["voice"], str) and raw["voice"].strip():
            resolved_voice = raw["voice"].strip()
        elif default_entry is not None:
            resolved_voice = default_entry[0]
        else:
            resolved_voice = DEFAULT_VOICE

    if lang_clean is not None:
        if default_entry is not None:
            resolved_locale: str | None = default_entry[1]
        elif "-" in lang_clean or "_" in lang_clean:
            resolved_locale = lang_clean.replace("_", "-")
        else:
            resolved_locale = storyboard_locale
    else:
        if storyboard_locale is not None:
            resolved_locale = storyboard_locale
        elif default_entry is not None:
            resolved_locale = default_entry[1]
        else:
            resolved_locale = None

    viewport_raw = raw.get("viewport", DEFAULT_VIEWPORT)
    if (
        not isinstance(viewport_raw, dict)
        or not isinstance(viewport_raw.get("width"), int)
        or not isinstance(viewport_raw.get("height"), int)
        or viewport_raw["width"] <= 0
        or viewport_raw["height"] <= 0
    ):
        raise ValueError("Storyboard 'viewport' must have positive integer 'width' and 'height'.")

    pad_default = float(raw.get("pad_seconds", 0.5))
    tail_seconds = float(raw.get("tail_seconds", 0.75))
    if pad_default < 0 or tail_seconds < 0:
        raise ValueError("'pad_seconds' and 'tail_seconds' must be non-negative.")

    seen_ids: set[str] = set()
    scenes: list[SceneSpec] = []
    for idx, entry in enumerate(raw_scenes):
        if not isinstance(entry, dict):
            raise ValueError(f"Scene #{idx} must be a JSON object.")

        scene_id = entry.get("id")
        if not isinstance(scene_id, str) or not SAFE_ID_RE.match(scene_id):
            raise ValueError(
                f"Scene #{idx} 'id' must be a filename-safe string matching {SAFE_ID_RE.pattern}."
            )
        if scene_id in seen_ids:
            raise ValueError(f"Duplicate scene id: '{scene_id}'")
        seen_ids.add(scene_id)

        text = _resolve_scene_text(scene_id, entry.get("text"), effective_lang)

        timing = entry.get("narration_timing", "after_actions")
        if timing not in VALID_TIMINGS:
            raise ValueError(f"Scene '{scene_id}' invalid narration_timing '{timing}'. Valid: {VALID_TIMINGS}")

        actions_raw = entry.get("actions", [])
        if not isinstance(actions_raw, list):
            raise ValueError(f"Scene '{scene_id}' 'actions' must be a list.")
        actions = [_validate_action(scene_id, a_idx, act) for a_idx, act in enumerate(actions_raw)]

        scene_pad = entry.get("pad_seconds")
        if scene_pad is not None:
            scene_pad = float(scene_pad)
            if scene_pad < 0:
                raise ValueError(f"Scene '{scene_id}' 'pad_seconds' must be non-negative.")

        scenes.append(
            SceneSpec(
                id=scene_id,
                text=text,
                actions=actions,
                narration_timing=timing,
                pad_seconds=scene_pad,
            )
        )

    return Storyboard(
        title=str(raw.get("title", path.stem)),
        voice=resolved_voice,
        rate=str(raw.get("rate", DEFAULT_RATE)),
        viewport={"width": viewport_raw["width"], "height": viewport_raw["height"]},
        pad_seconds=pad_default,
        tail_seconds=tail_seconds,
        subtitles=bool(raw.get("subtitles", True)),
        scenes=scenes,
        lang=effective_lang,
        locale=resolved_locale,
    )


def get_media_duration(media_path: Path) -> float:
    """Measure exact media file duration in seconds using ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "json",
        str(media_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(result.stdout)
    duration = data.get("format", {}).get("duration")
    if duration is None:
        raise RuntimeError(f"ffprobe did not return a duration for {media_path}")
    return float(duration)


async def _synthesize_edge_once(text: str, voice: str, rate: str, out_path: Path) -> None:
    """Synthesize a single MP3 file via edge_tts Python API or CLI fallback."""
    try:
        import edge_tts  # type: ignore[import-not-found]
    except ImportError:
        edge_tts_bin = shutil.which("edge-tts")
        if not edge_tts_bin:
            raise RuntimeError("Neither Python package 'edge_tts' nor CLI 'edge-tts' was found.")
        subprocess.run(
            [
                edge_tts_bin,
                "--voice",
                voice,
                "--rate",
                rate,
                "--text",
                text,
                "--write-media",
                str(out_path),
            ],
            check=True,
        )
    else:
        communicate = edge_tts.Communicate(text, voice, rate=rate)
        await communicate.save(str(out_path))


async def synthesize_narration(
    scene: SceneSpec,
    out_dir: Path,
    voice: str,
    rate: str,
    skip_tts: bool,
    tts_engine: str = "edge",
    tts_retries: int = 6,
) -> tuple[Path, float]:
    """Generate or reuse an MP3 voiceover clip and return (path, duration_sec)."""
    mp3_path = out_dir / f"{scene.id}.mp3"
    if skip_tts:
        if not mp3_path.is_file() or mp3_path.stat().st_size == 0:
            raise FileNotFoundError(
                f"--skip-tts specified, but audio clip is missing or empty: {mp3_path}"
            )
        return mp3_path, get_media_duration(mp3_path)

    tmp_path = mp3_path.with_suffix(".tmp.mp3")
    if tts_engine == "silent":
        duration = max(1.5, len(scene.text.split()) / 2.5)
        tmp_path.unlink(missing_ok=True)
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=24000:cl=mono",
                "-t",
                f"{duration:.3f}",
                "-q:a",
                "9",
                str(tmp_path),
            ],
            check=True,
        )
        tmp_path.replace(mp3_path)
        return mp3_path, get_media_duration(mp3_path)

    attempts = max(1, tts_retries)
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        tmp_path.unlink(missing_ok=True)
        try:
            await _synthesize_edge_once(scene.text, voice, rate, tmp_path)
            if not tmp_path.is_file() or tmp_path.stat().st_size == 0:
                raise RuntimeError("edge-tts wrote an empty audio file.")
            tmp_path.replace(mp3_path)
            return mp3_path, get_media_duration(mp3_path)
        except Exception as exc:
            last_error = exc
            tmp_path.unlink(missing_ok=True)
            if attempt < attempts:
                delay = min(4.0, 1.0 * attempt)
                print(
                    f"[TTS] Retry {attempt}/{attempts} for '{scene.id}' after error: {exc}",
                    file=sys.stderr,
                )
                await asyncio.sleep(delay)

    raise RuntimeError(
        f"edge-tts failed for scene '{scene.id}' after {attempts} attempts: {last_error}"
    )


async def run_action(page: Any, action: dict[str, Any]) -> None:
    """Execute a single declarative Playwright page action."""
    atype = action["type"]
    if atype == "goto":
        await page.goto(action["url"], wait_until=action.get("wait_until", "networkidle"))
    elif atype == "click":
        kwargs: dict[str, Any] = {}
        if "timeout_ms" in action:
            kwargs["timeout"] = int(action["timeout_ms"])
        await page.click(action["selector"], **kwargs)
    elif atype == "fill":
        await page.fill(action["selector"], str(action["value"]))
    elif atype == "type":
        await page.type(
            action["selector"],
            str(action["text"]),
            delay=int(action.get("delay_ms", 50)),
        )
    elif atype == "press":
        await page.press(action["selector"], str(action["key"]))
    elif atype == "hover":
        await page.hover(action["selector"])
    elif atype == "wait_for":
        kwargs = {"state": action.get("state", "visible")}
        if "timeout_ms" in action:
            kwargs["timeout"] = int(action["timeout_ms"])
        await page.wait_for_selector(action["selector"], **kwargs)
    elif atype == "sleep":
        await page.wait_for_timeout(int(float(action["seconds"]) * 1000))
    elif atype == "scroll":
        if "selector" in action:
            await page.locator(action["selector"]).scroll_into_view_if_needed()
        else:
            x = int(action.get("x", 0))
            y = int(action.get("y", 0))
            await page.evaluate("([x, y]) => window.scrollTo(x, y)", [x, y])
    elif atype == "evaluate":
        await page.evaluate(action["expression"])


async def record_scenes(
    storyboard: Storyboard,
    audio_clips: list[tuple[SceneSpec, Path, float]],
    out_dir: Path,
    headed: bool,
) -> tuple[Path, list[SceneTiming], dict[str, float]]:
    """Record storyboard scenes in Chromium and return video path + measured timestamps."""
    try:
        from playwright.async_api import async_playwright  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "Python package 'playwright' is not available in the active Python environment."
        ) from exc

    raw_timings: list[dict[str, Any]] = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=not headed)
        context_kwargs: dict[str, Any] = {
            "viewport": storyboard.viewport,
            "record_video_dir": str(out_dir),
            "record_video_size": storyboard.viewport,
        }
        if storyboard.locale:
            context_kwargs["locale"] = storyboard.locale
        context = await browser.new_context(**context_kwargs)
        page = await context.new_page()

        # Paint an initial frame before starting the wall-clock reference timer.
        await page.set_content("")
        await page.wait_for_timeout(100)
        record_start = time.monotonic()

        for scene, audio_path, audio_duration in audio_clips:
            pad = storyboard.pad_seconds if scene.pad_seconds is None else scene.pad_seconds
            hold_target = audio_duration + pad

            if scene.narration_timing == "before_actions":
                actual_start = time.monotonic() - record_start
                action_t0 = time.monotonic()
                for action in scene.actions:
                    await run_action(page, action)
                elapsed_actions = time.monotonic() - action_t0
                remaining = max(0.0, hold_target - elapsed_actions)
                if remaining > 0:
                    await page.wait_for_timeout(int(round(remaining * 1000)))
            else:
                for action in scene.actions:
                    await run_action(page, action)
                actual_start = time.monotonic() - record_start
                if hold_target > 0:
                    await page.wait_for_timeout(int(round(hold_target * 1000)))

            raw_timings.append(
                {
                    "scene": scene,
                    "audio_path": audio_path,
                    "audio_duration": audio_duration,
                    "pad_seconds": pad,
                    "raw_start": actual_start,
                }
            )

        if storyboard.tail_seconds > 0:
            await page.wait_for_timeout(int(round(storyboard.tail_seconds * 1000)))

        wall_total = time.monotonic() - record_start
        video = page.video
        if video is None:
            await context.close()
            await browser.close()
            raise RuntimeError("Playwright page.video is None; video recording failed to initialize.")

        video_path = Path(await video.path())
        await context.close()
        await browser.close()

    video_duration = get_media_duration(video_path)
    raw_offset = max(0.0, wall_total - video_duration)
    startup_offset = raw_offset if raw_offset < 5.0 else 0.0
    print(
        f"Recorded video: wall_total={wall_total:.3f}s, "
        f"video_duration={video_duration:.3f}s, startup_offset={startup_offset:.3f}s"
    )

    timings: list[SceneTiming] = []
    for item in raw_timings:
        start = max(0.0, item["raw_start"] - startup_offset)
        end = start + item["audio_duration"]
        scene = item["scene"]
        timings.append(
            SceneTiming(
                id=scene.id,
                text=scene.text,
                audio_path=str(item["audio_path"]),
                audio_duration=round(item["audio_duration"], 3),
                pad_seconds=round(item["pad_seconds"], 3),
                narration_timing=scene.narration_timing,
                raw_start=round(item["raw_start"], 3),
                start=round(start, 3),
                end=round(end, 3),
            )
        )

    metrics = {
        "wall_total": round(wall_total, 3),
        "video_duration": round(video_duration, 3),
        "startup_offset": round(startup_offset, 3),
    }
    return video_path, timings, metrics


def format_srt_time(seconds: float) -> str:
    """Convert non-negative seconds into SRT timestamp format HH:MM:SS,mmm."""
    total_ms = max(0, int(round(seconds * 1000)))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    s = total_s % 60
    m = (total_s // 60) % 60
    h = total_s // 3600
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(timings: list[SceneTiming], srt_path: Path) -> None:
    """Write SRT caption entries from measured scene timings."""
    lines: list[str] = []
    for idx, item in enumerate(timings, start=1):
        lines.append(
            f"{idx}\n{format_srt_time(item.start)} --> {format_srt_time(item.end)}\n{item.text}\n"
        )
    srt_path.write_text("\n".join(lines), encoding="utf-8")


def mix_audio_tracks(timings: list[SceneTiming], mixed_audio_path: Path) -> None:
    """Place each scene MP3 at its exact timestamp using ffmpeg adelay + amix."""
    if not timings:
        raise ValueError("Cannot mix audio tracks: timeline is empty.")

    cmd: list[str] = ["ffmpeg", "-y"]
    filter_parts: list[str] = []
    labels: list[str] = []

    for idx, item in enumerate(timings):
        cmd.extend(["-i", item.audio_path])
        delay_ms = max(0, int(round(item.start * 1000)))
        label = f"a{idx}"
        labels.append(f"[{label}]")
        chain = f"[{idx}:a]aresample=48000,aformat=channel_layouts=stereo"
        if delay_ms > 0:
            chain += f",adelay={delay_ms}:all=1"
        chain += f"[{label}]"
        filter_parts.append(chain)

    if len(timings) == 1:
        map_label = "[a0]"
    else:
        map_label = "[aout]"
        filter_parts.append(
            f"{''.join(labels)}amix=inputs={len(timings)}:duration=longest:"
            f"dropout_transition=0:normalize=0{map_label}"
        )

    cmd.extend(
        [
            "-filter_complex",
            ";".join(filter_parts),
            "-map",
            map_label,
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            str(mixed_audio_path),
        ]
    )
    subprocess.run(cmd, check=True)


def mux_final_video(
    video_path: Path,
    mixed_audio_path: Path,
    srt_path: Path,
    output_path: Path,
    out_dir: Path,
    burn_subtitles: bool,
) -> None:
    """Mux raw WebM video, AAC narration track, and optional burned-in SRT subtitles."""
    cmd: list[str] = [
        "ffmpeg",
        "-y",
        "-i",
        str(video_path.resolve()),
        "-i",
        str(mixed_audio_path.resolve()),
    ]
    if burn_subtitles:
        # Run ffmpeg in out_dir with relative captions.srt to avoid filter path escaping issues.
        cmd.extend(["-vf", f"subtitles={srt_path.name}:force_style='{SUBTITLE_STYLE}'"])

    cmd.extend(
        [
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            str(output_path.resolve()),
        ]
    )
    subprocess.run(cmd, cwd=out_dir.resolve(), check=True)


def extract_keyframes(video_path: Path, frames_dir: Path) -> list[Path]:
    """Extract 1 fps JPEG keyframes for multimodal QA inspection."""
    frames_dir.mkdir(parents=True, exist_ok=True)
    for existing in frames_dir.glob("frame_*.jpg"):
        existing.unlink()

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(video_path),
            "-vf",
            "fps=1",
            str(frames_dir / "frame_%04d.jpg"),
        ],
        check=True,
    )
    return sorted(frames_dir.glob("frame_*.jpg"))


def print_dry_run(storyboard: Storyboard, out_dir: Path, output_path: Path) -> None:
    """Print validated storyboard plan without executing external tools."""
    print(f"Storyboard: {storyboard.title}")
    lang_info = f" | Lang: {storyboard.lang}" if storyboard.lang else ""
    locale_info = f" | Locale: {storyboard.locale}" if storyboard.locale else ""
    print(f"Voice: {storyboard.voice} (rate={storyboard.rate}){lang_info}{locale_info}")
    print(f"Viewport: {storyboard.viewport['width']}x{storyboard.viewport['height']}")
    print(f"Subtitles: {storyboard.subtitles} | Out dir: {out_dir} | Output: {output_path}")
    print(f"Scenes ({len(storyboard.scenes)}):")
    for idx, scene in enumerate(storyboard.scenes, start=1):
        pad = storyboard.pad_seconds if scene.pad_seconds is None else scene.pad_seconds
        print(
            f"  {idx}. [{scene.id}] timing={scene.narration_timing} "
            f"actions={len(scene.actions)} pad={pad}s :: {scene.text}"
        )


async def async_main(argv: list[str] | None = None) -> int:
    """Orchestrate storyboard loading, TTS synthesis, Playwright capture, and ffmpeg muxing."""
    args = parse_args(argv)
    storyboard = load_storyboard(
        args.storyboard,
        lang_override=args.lang,
        voice_override=args.voice,
    )
    out_dir = args.out_dir
    output_path = args.output if args.output is not None else out_dir / "final_demo.mp4"

    if args.dry_run:
        print_dry_run(storyboard, out_dir, output_path)
        return 0

    if args.tts_only and args.skip_tts:
        raise ValueError("--tts-only and --skip-tts cannot be used together.")

    out_dir.mkdir(parents=True, exist_ok=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Stage 1: Synthesize or reuse narration clips and measure exact durations.
    audio_clips: list[tuple[SceneSpec, Path, float]] = []
    for idx, scene in enumerate(storyboard.scenes):
        if idx > 0 and not args.skip_tts and args.tts_engine == "edge":
            await asyncio.sleep(0.5)
        mp3_path, duration = await synthesize_narration(
            scene=scene,
            out_dir=out_dir,
            voice=storyboard.voice,
            rate=storyboard.rate,
            skip_tts=args.skip_tts,
            tts_engine=args.tts_engine,
            tts_retries=args.tts_retries,
        )
        print(f"[TTS] {scene.id}: {duration:.3f}s -> {mp3_path}")
        audio_clips.append((scene, mp3_path, duration))

    if args.tts_only:
        summary = [
            {"id": scene.id, "audio_path": str(path), "duration": round(dur, 3)}
            for scene, path, dur in audio_clips
        ]
        (out_dir / "tts_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(f"TTS-only complete ({len(audio_clips)} clips). Summary written to {out_dir / 'tts_summary.json'}")
        return 0

    # Stage 2: Record browser interactions with wall-clock timing.
    video_path, timings, metrics = await record_scenes(
        storyboard=storyboard,
        audio_clips=audio_clips,
        out_dir=out_dir,
        headed=args.headed,
    )

    # Stage 3: Write captions, timeline log, and mixed AAC narration track.
    srt_path = out_dir / "captions.srt"
    write_srt(timings, srt_path)

    timeline_payload = {
        "title": storyboard.title,
        "video_path": str(video_path),
        "metrics": metrics,
        "scenes": [asdict(t) for t in timings],
    }
    (out_dir / "timeline.json").write_text(json.dumps(timeline_payload, indent=2), encoding="utf-8")

    mixed_audio_path = out_dir / "narration.m4a"
    mix_audio_tracks(timings, mixed_audio_path)

    # Stage 4: Mux final MP4 with optional burned-in subtitles.
    burn_subtitles = storyboard.subtitles and not args.no_subtitles
    mux_final_video(
        video_path=video_path,
        mixed_audio_path=mixed_audio_path,
        srt_path=srt_path,
        output_path=output_path,
        out_dir=out_dir,
        burn_subtitles=burn_subtitles,
    )
    print(f"Final narrated video saved to: {output_path}")

    # Optional Stage 5: Extract 1 fps keyframes for visual QA.
    if args.extract_frames:
        frames = extract_keyframes(output_path, out_dir / "frames")
        print(f"Extracted {len(frames)} keyframes into {out_dir / 'frames'}")

    return 0


def main() -> int:
    try:
        return asyncio.run(async_main())
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
