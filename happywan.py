#!/usr/bin/env python3
"""Create a HappyWan video through the Alibaba Cloud Model Studio Token Plan.

HappyWan is billed per input/output video second, not per LLM token. Before
submitting an asynchronous task this tool prints an estimate (billable video
seconds, a video-token equivalent, and the Singapore list price) and asks for
confirmation. It then polls the task and downloads the finished MP4.

Token Plan credentials:
    export TOKEN_PLAN_API_KEY=sk-sp-...        # preferred
    # or export ANTHROPIC_AUTH_TOKEN=sk-sp-...

Examples:
    python3 happywan.py --prompt-file prompts/01_action.txt --duration 45 --resolution 480P
    python3 happywan.py --prompt-file prompts/02_nature.txt --duration 45 --resolution 480P \
        --output videos/02_nature.mp4
    python3 happywan.py --preset intro --duration 10 --resolution 720P
    python3 happywan.py --prompt-file prompts/01_action.txt --dry-run
"""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
DEFAULT_BASE_URL = "https://token-plan.ap-southeast-1.maas.aliyuncs.com"
DEFAULT_MODEL = "happywan"
FPS = 24
MAX_PROMPT_CHARS = 25_000
MAX_IMAGE_BYTES = 30 * 1024 * 1024
MAX_AUDIO_BYTES = 15 * 1024 * 1024
MAX_REFERENCE_SECONDS = 45.0

PRICE_USD_PER_SECOND = {
    "480P": 0.05,
    "720P": 0.10,
    "1080P": 0.20,
}

DIMENSIONS = {
    "480P": {
        "16:9": (854, 480),
        "4:3": (752, 560),
        "1:1": (640, 640),
        "3:4": (560, 752),
        "9:16": (480, 854),
        "21:9": (992, 432),
    },
    "720P": {
        "16:9": (1280, 720),
        "4:3": (1112, 834),
        "1:1": (960, 960),
        "3:4": (834, 1112),
        "9:16": (720, 1280),
        "21:9": (1470, 630),
    },
    "1080P": {
        "16:9": (1920, 1080),
        "4:3": (1664, 1248),
        "1:1": (1440, 1440),
        "3:4": (1248, 1664),
        "9:16": (1080, 1920),
        "21:9": (2206, 946),
    },
}

IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".gif": "image/gif",
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
}
AUDIO_MIME = {".wav": "audio/wav", ".mp3": "audio/mpeg"}

INTRO_PROMPT = (
    "Cinematic broadcast intro for an autonomous robot combat arena. Two swarms of sleek "
    "humanoid combat robots face off across a neon-lit industrial arena at night: Team Alpha "
    "with warm amber accents on the left, Team Beta with cool cyan accents on the right. "
    "A low-angle drone shot skims over a wet reflective floor with glowing lane markings, "
    "modular cover blocks and supply crates, then rises into a wide standoff. Rain mist, "
    "volumetric spotlights, holographic HUD particles, anamorphic lens flares. Slow push-in "
    "followed by a fast lateral sweep between the two front ranks. Photorealistic, high "
    "contrast, teal-and-orange grade, 35mm anamorphic, shallow depth of field, dramatic "
    "cinematic sound design. No text, no logos, no watermarks."
)

POSTMATCH_PROMPT = (
    "Cinematic post-match broadcast sequence for an autonomous robot combat arena. "
    "Slow-motion low-angle tracking shot through drifting smoke and sparks: the victorious "
    "humanoid combat robot walks past wrecked enemy machines, neon floor markings flickering, "
    "damaged cover blocks and spent shell casings scattered across the wet reflective floor. "
    "Holographic score particles and stadium lights flare in the background. The camera orbits "
    "the winner as it raises a weapon, then pulls back to reveal the silent arena and the "
    "defeated squad. Photorealistic, high contrast, teal-and-orange grade, 35mm anamorphic, "
    "shallow depth of field, dramatic cinematic sound design. No text, no logos, no watermarks."
)


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def human_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def price_per_second(resolution: str) -> float:
    override = os.environ.get(f"HAPPYWAN_PRICE_{resolution}")
    if override:
        return float(override)
    return PRICE_USD_PER_SECOND[resolution]


def credit_estimate(usd: float) -> tuple[int, int]:
    low_rate = 0.00030
    high_rate = 0.00015
    return round(usd / low_rate), round(usd / high_rate)


def resolve_prompt(args: argparse.Namespace) -> str:
    if args.prompt_file:
        text = Path(args.prompt_file).expanduser().read_text(encoding="utf-8").strip()
    elif args.prompt:
        text = args.prompt.strip()
    elif args.preset == "intro":
        text = INTRO_PROMPT
    elif args.preset == "postmatch":
        text = POSTMATCH_PROMPT
    else:
        raise SystemExit("Provide --prompt, --prompt-file, or --preset intro/postmatch.")
    if not text:
        raise SystemExit("The prompt is empty.")
    if len(text) > MAX_PROMPT_CHARS:
        raise SystemExit(f"The prompt is {len(text)} characters; HappyWan allows at most {MAX_PROMPT_CHARS}.")
    return text


def resolve_api_key(base_url: str) -> tuple[str, str]:
    value = ""
    name = ""
    for candidate in ("TOKEN_PLAN_API_KEY", "ANTHROPIC_AUTH_TOKEN", "DASHSCOPE_API_KEY"):
        if os.environ.get(candidate):
            value = os.environ[candidate]
            name = candidate
            break
    if not value:
        raise SystemExit(
            "No API key found. Export TOKEN_PLAN_API_KEY=sk-sp-... "
            "(or ANTHROPIC_AUTH_TOKEN / DASHSCOPE_API_KEY)."
        )
    if "token-plan" in base_url and not value.startswith("sk-sp-"):
        print(
            "Warning: Token Plan keys normally start with sk-sp-; this key may be billed pay-as-you-go.",
            file=sys.stderr,
        )
    if value.startswith("sk-sp-") and "token-plan" not in base_url:
        print(
            "Warning: sk-sp- keys belong to the Token Plan endpoint "
            f"{DEFAULT_BASE_URL}; check HAPPYWAN_BASE_URL.",
            file=sys.stderr,
        )
    return value, name


def probe_duration(path: Path) -> float | None:
    try:
        output = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nw=1:nk=1",
                str(path),
            ],
            text=True,
            timeout=30,
        )
        return float(output.strip())
    except Exception:
        return None


def probe_video(path: Path) -> dict | None:
    try:
        output = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height,r_frame_rate:format=duration",
                "-of",
                "json",
                str(path),
            ],
            text=True,
            timeout=30,
        )
        return json.loads(output)
    except Exception:
        return None


def mime_for(path: Path, kind: str) -> str:
    suffix = path.suffix.lower()
    table = AUDIO_MIME if kind == "reference_audio" else IMAGE_MIME
    if suffix in table:
        return table[suffix]
    guessed, _ = mimetypes.guess_type(path.name)
    if guessed:
        return guessed
    return "audio/wav" if kind == "reference_audio" else "image/png"


def add_media(
    entries: list[dict], sources: list[dict], kind: str, source: str
) -> None:
    source = str(source)
    if source.startswith("data:"):
        entries.append({"type": kind, "url": source})
        sources.append({"type": kind, "source": "<inline data URI>", "bytes": len(source)})
        return
    if source.startswith(("http://", "https://", "oss://")):
        entries.append({"type": kind, "url": source})
        sources.append({"type": kind, "source": source})
        return
    path = Path(source).expanduser()
    if not path.is_file():
        raise SystemExit(f"Media file not found: {path}")
    if kind == "reference_video":
        raise SystemExit(
            "HappyWan accepts reference_video only as a public http(s):// or oss:// URL. "
            f"Upload {path} first and pass its URL."
        )
    size = path.stat().st_size
    limit = MAX_AUDIO_BYTES if kind == "reference_audio" else MAX_IMAGE_BYTES
    if size > limit:
        raise SystemExit(
            f"{path} is {human_bytes(size)}; the limit for {kind} is {human_bytes(limit)}."
        )
    mime = mime_for(path, kind)
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    entries.append({"type": kind, "url": f"data:{mime};base64,{encoded}"})
    sources.append({"type": kind, "source": str(path), "bytes": size, "mime": mime})


def build_media(args: argparse.Namespace) -> tuple[list[dict], list[dict]]:
    entries: list[dict] = []
    sources: list[dict] = []
    if args.first_frame:
        add_media(entries, sources, "first_frame", args.first_frame)
    if args.last_frame:
        add_media(entries, sources, "last_frame", args.last_frame)
    for source in args.reference_image:
        add_media(entries, sources, "reference_image", source)
    for source in args.reference_video:
        add_media(entries, sources, "reference_video", source)
    for source in args.reference_audio:
        add_media(entries, sources, "reference_audio", source)
    return entries, sources


def validate_media(args: argparse.Namespace, task: str, media: list[dict], sources: list[dict]) -> None:
    has_frame = args.first_frame is not None or args.last_frame is not None
    has_reference = any(m["type"].startswith("reference_") for m in media)
    if has_frame and has_reference:
        raise SystemExit(
            "first_frame/last_frame cannot be combined with reference_image/reference_video/reference_audio."
        )
    if task == "reference" and not has_reference:
        raise SystemExit("reference mode needs at least one reference image, video, or audio clip.")
    if task in {"edit", "extend"}:
        videos = [m for m in media if m["type"] == "reference_video"]
        if not videos:
            raise SystemExit(f"{task} mode needs a reference_video URL.")
        if task == "edit" and len(videos) != 1:
            raise SystemExit("edit mode needs exactly one reference_video.")
    image_count = sum(1 for m in media if m["type"] == "reference_image")
    video_count = sum(1 for m in media if m["type"] == "reference_video")
    audio_count = sum(1 for m in media if m["type"] == "reference_audio")
    if image_count > 50:
        raise SystemExit("At most 50 reference images are allowed.")
    if video_count > 10:
        raise SystemExit("At most 10 reference videos are allowed.")
    if audio_count > 10:
        raise SystemExit("At most 10 reference audio clips are allowed.")
    known_audio = 0.0
    for source in sources:
        if source["type"] == "reference_audio" and not source["source"].startswith(("http", "oss://", "<inline")):
            duration = probe_duration(Path(source["source"]))
            if duration:
                known_audio += duration
    if known_audio > MAX_REFERENCE_SECONDS:
        raise SystemExit(
            f"Local reference audio totals {known_audio:.1f}s; the limit is {MAX_REFERENCE_SECONDS:.0f}s."
        )
    if sources and known_audio == 0.0 and audio_count:
        print(
            "Note: reference audio durations could not be measured from URLs; "
            "HappyWan limits video and audio references to 45s combined.",
            file=sys.stderr,
        )


def resolve_task(args: argparse.Namespace, media: list[dict]) -> str:
    task = args.task
    has_frame = args.first_frame is not None or args.last_frame is not None
    has_reference = any(m["type"].startswith("reference_") for m in media)
    if task == "auto" and has_reference and not has_frame:
        task = "reference"
    return task


def build_payload(
    args: argparse.Namespace, prompt: str, media: list[dict], task: str, duration: int
) -> dict:
    parameters = {
        "reference_task_type": task,
        "resolution": args.resolution,
        "ratio": args.ratio,
        "duration": duration,
        "audio": args.audio,
        "return_last_frame": args.return_last_frame,
        "output_format": "mp4",
        "watermark": args.watermark,
    }
    payload: dict = {
        "model": args.model,
        "input": {"prompt": prompt},
        "parameters": parameters,
    }
    if media:
        payload["input"]["media"] = media
    return payload


def estimate(
    args: argparse.Namespace, task: str, duration: int, sources: list[dict]
) -> dict:
    if duration == -1:
        if task == "edit" and args.input_video_seconds:
            output_seconds = float(args.input_video_seconds)
        else:
            output_seconds = 45.0
    else:
        output_seconds = float(duration)
    input_seconds = float(args.input_video_seconds or 0.0)
    billed_seconds = output_seconds + input_seconds
    price = price_per_second(args.resolution)
    usd = billed_seconds * price
    ratio = args.ratio if args.ratio != "adaptive" else "16:9"
    width, height = DIMENSIONS[args.resolution][ratio]
    tokens = width * height * FPS * billed_seconds / 1024
    credits_low, credits_high = credit_estimate(usd)
    return {
        "output_seconds": output_seconds,
        "input_seconds": input_seconds,
        "billed_seconds": billed_seconds,
        "price_per_second": price,
        "usd": usd,
        "width": width,
        "height": height,
        "tokens": tokens,
        "credits_low": credits_low,
        "credits_high": credits_high,
        "smart_duration": duration == -1,
    }


def print_preview(
    args: argparse.Namespace,
    prompt: str,
    task: str,
    duration: int,
    sources: list[dict],
    est: dict,
) -> None:
    endpoint_kind = "Token Plan" if "token-plan" in args.base_url else "custom endpoint"
    print("HappyWan generation preview")
    print(f"  endpoint     : {args.base_url} ({endpoint_kind})")
    print(f"  model        : {args.model}")
    print(f"  task         : {task}")
    print(f"  resolution   : {args.resolution} ({est['width']}x{est['height']})")
    print(f"  ratio        : {args.ratio}")
    if duration == -1:
        print("  duration     : smart (worst case 45s for the estimate)")
    else:
        print(f"  duration     : {duration}s")
    print(f"  audio        : {'yes' if args.audio else 'no'}")
    print(f"  prompt       : {len(prompt)} chars")
    if sources:
        print("  media        :")
        for source in sources:
            size = f" ({human_bytes(source['bytes'])})" if source.get("bytes") else ""
            print(f"    - {source['type']}: {source['source']}{size}")
    else:
        print("  media        : none (text-to-video)")

    print("Estimated usage (HappyWan bills video seconds, not LLM tokens):")
    print(f"  output video : {est['output_seconds']:.1f}s")
    print(f"  input video  : {est['input_seconds']:.1f}s")
    print(f"  billable     : {est['billed_seconds']:.1f}s")
    print(
        f"  video tokens : {est['tokens']:,.0f} "
        f"({est['width']}x{est['height']} x {FPS}fps x {est['billed_seconds']:.1f}s / 1024)"
    )
    print(
        f"  list price   : ${est['usd']:,.4f} "
        f"({args.resolution} ${est['price_per_second']:.2f}/s, Singapore)"
    )
    print(
        f"  credits      : ~{est['credits_low']:,.0f}-{est['credits_high']:,.0f} "
        "(rough plan-rate equivalent; actual video Credits settle after the task)"
    )
    if est["input_seconds"] == 0.0 and (
        args.reference_video or task in {"edit", "extend"}
    ):
        print(
            "  warning      : input-video duration is unknown; pass --input-video-seconds "
            "to include it in the cost estimate."
        )


def sanitized_payload(
    args: argparse.Namespace, prompt: str, media: list[dict], sources: list[dict], task: str, duration: int
) -> dict:
    payload = build_payload(args, prompt, [], task, duration)
    if sources:
        payload["input"]["media"] = [
            {"type": source["type"], "url": source["source"]} for source in sources
        ]
    return payload


def api_headers(key: str, submit: bool) -> dict:
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    if submit:
        headers["X-DashScope-Async"] = "enable"
    return headers


def submit_task(base_url: str, key: str, payload: dict) -> dict:
    url = base_url.rstrip("/") + "/api/v1/services/aigc/video-generation/video-synthesis"
    try:
        response = requests.post(
            url, headers=api_headers(key, True), json=payload, timeout=180
        )
    except requests.RequestException as exc:
        raise SystemExit(f"HappyWan submit failed: {exc}") from exc
    try:
        data = response.json()
    except ValueError:
        data = None
    if not response.ok:
        if isinstance(data, dict):
            detail = f"{data.get('code', response.status_code)}: {data.get('message', '')}"
            request_id = data.get("request_id")
            if request_id:
                detail += f" (request_id {request_id})"
        else:
            detail = response.text[:500]
        raise SystemExit(f"HappyWan submit failed: {detail}")
    output = (data or {}).get("output", {})
    if not output.get("task_id"):
        raise SystemExit(f"HappyWan returned no task_id: {json.dumps(data, ensure_ascii=False)}")
    return data


def poll_task(base_url: str, key: str, task_id: str, interval: float, timeout: float) -> dict:
    url = base_url.rstrip("/") + f"/api/v1/tasks/{task_id}"
    started = time.time()
    while True:
        elapsed = time.time() - started
        if elapsed > timeout:
            raise SystemExit(
                f"Timed out after {timeout:.0f}s waiting for task {task_id}. "
                "The task stays queryable for 24 hours."
            )
        time.sleep(interval)
        try:
            response = requests.get(url, headers=api_headers(key, False), timeout=60)
        except requests.RequestException as exc:
            print(f"  poll error: {exc}", file=sys.stderr)
            continue
        try:
            data = response.json()
        except ValueError:
            print(f"  poll returned HTTP {response.status_code}", file=sys.stderr)
            continue
        if not response.ok:
            print(f"  poll HTTP {response.status_code}: {data}", file=sys.stderr)
            continue
        output = data.get("output", {})
        status = output.get("task_status", "UNKNOWN")
        print(f"  [{time.time() - started:6.1f}s] {status}")
        if status == "SUCCEEDED":
            return data
        if status in {"FAILED", "CANCELED", "UNKNOWN"}:
            detail = f"{output.get('code', '')}: {output.get('message', '')}".strip(": ")
            raise SystemExit(f"HappyWan task {task_id} {status} {detail}".strip())


def download_video(url: str, output: Path) -> int:
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + ".part")
    try:
        with requests.get(url, stream=True, timeout=180) as response:
            response.raise_for_status()
            total = 0
            with temporary.open("wb") as handle:
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        handle.write(chunk)
                        total += len(chunk)
    except requests.RequestException as exc:
        temporary.unlink(missing_ok=True)
        raise SystemExit(f"Download failed: {exc}\nThe video URL is valid for 24 hours: {url}") from exc
    if total == 0:
        temporary.unlink(missing_ok=True)
        raise SystemExit(f"Downloaded an empty file; the video URL is valid for 24 hours: {url}")
    temporary.replace(output)
    return total


def download_last_frame(url: str, video_output: Path) -> tuple[Path, int]:
    suffix = Path(url.split("?", 1)[0]).suffix or ".jpg"
    frame_path = video_output.with_name(f"{video_output.stem}_last_frame{suffix}")
    size = download_video(url, frame_path)
    return frame_path, size


def resolve_output(path: Path, overwrite: bool) -> Path:
    if not path.exists() or overwrite:
        return path
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return path.with_name(f"{path.stem}_{stamp}{path.suffix}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Create a HappyWan video via the Alibaba Cloud Model Studio Token Plan. "
            "Shows an estimated billable duration, token equivalent, and list price, "
            "then asks before submitting."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--prompt", help="Video description (overrides --preset).")
    parser.add_argument("--prompt-file", help="Read the video description from a file.")
    parser.add_argument("--preset", choices=["intro", "postmatch"], help="Use a built-in prompt.")
    parser.add_argument("--model", default=os.environ.get("HAPPYWAN_MODEL", DEFAULT_MODEL))
    parser.add_argument(
        "--task",
        choices=["auto", "reference", "edit", "extend"],
        default="auto",
        help="HappyWan task type; reference is inferred when reference media is supplied.",
    )
    parser.add_argument(
        "--resolution",
        choices=["480P", "720P", "1080P"],
        default=os.environ.get("HAPPYWAN_RESOLUTION", "720P"),
    )
    parser.add_argument(
        "--ratio",
        choices=["adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"],
        default=os.environ.get("HAPPYWAN_RATIO", "16:9"),
    )
    parser.add_argument(
        "--duration",
        type=int,
        default=None,
        help="Output seconds: -1 (smart) or 2..45. Defaults to 10 for --preset intro, else 5.",
    )
    parser.add_argument(
        "--audio",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Include generated audio.",
    )
    parser.add_argument("--first-frame", help="Image path or URL used as the first frame.")
    parser.add_argument("--last-frame", help="Image path or URL used as the last frame.")
    parser.add_argument(
        "--reference-image", action="append", default=[], help="Reference image path or URL."
    )
    parser.add_argument(
        "--reference-video", action="append", default=[], help="Reference video URL (http/oss)."
    )
    parser.add_argument(
        "--reference-audio", action="append", default=[], help="Reference audio path or URL."
    )
    parser.add_argument("--return-last-frame", action="store_true")
    parser.add_argument("--watermark", action="store_true")
    parser.add_argument("--output", type=Path, help="Output MP4 path.")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite an existing output.")
    parser.add_argument("--manifest", type=Path, help="Sidecar JSON path.")
    parser.add_argument(
        "--input-video-seconds",
        type=float,
        help="Known input-video duration for reference/edit/extend cost estimates.",
    )
    parser.add_argument("--max-usd", type=float, default=None, help="Abort if the estimate exceeds this.")
    parser.add_argument("--yes", "-y", action="store_true", help="Skip the confirmation prompt.")
    parser.add_argument("--dry-run", action="store_true", help="Print the estimate and payload; do not submit.")
    parser.add_argument(
        "--base-url",
        default=os.environ.get("HAPPYWAN_BASE_URL", DEFAULT_BASE_URL),
        help="API base URL.",
    )
    parser.add_argument("--poll-interval", type=float, default=10.0)
    parser.add_argument("--timeout", type=float, default=1800.0)
    args = parser.parse_args()

    if args.duration is None:
        duration = 10 if args.preset == "intro" else 5
    else:
        duration = args.duration
    if duration != -1 and not (2 <= duration <= 45):
        raise SystemExit("--duration must be -1 or an integer from 2 to 45.")
    if args.task in {"edit", "extend"} and args.ratio != "adaptive":
        raise SystemExit("--ratio must be adaptive for edit and extend tasks.")
    if args.task == "edit" and duration != -1:
        print("Note: edit tasks use duration=-1; overriding.", file=sys.stderr)
        duration = -1
    if args.task == "edit" and not args.input_video_seconds:
        print(
            "Warning: pass --input-video-seconds for an accurate edit-task cost estimate.",
            file=sys.stderr,
        )

    if args.model != "happywan" and "token-plan" in args.base_url:
        print(
            "Warning: Token Plan lists `happywan`; other model IDs may be rejected or billed differently.",
            file=sys.stderr,
        )

    prompt = resolve_prompt(args)
    media, sources = build_media(args)
    task = resolve_task(args, media)
    validate_media(args, task, media, sources)
    if not prompt and not media:
        raise SystemExit("Provide a prompt or media.")
    if task in {"edit", "extend"} and args.ratio != "adaptive":
        raise SystemExit("--ratio must be adaptive for edit and extend tasks.")

    payload = build_payload(args, prompt, media, task, duration)
    est = estimate(args, task, duration, sources)
    print_preview(args, prompt, task, duration, sources, est)

    if args.max_usd is not None and est["usd"] > args.max_usd:
        raise SystemExit(
            f"Estimated ${est['usd']:.4f} exceeds --max-usd ${args.max_usd:.4f}; nothing submitted."
        )

    if args.dry_run:
        print("Dry run payload (media data is shown by source, not inlined):")
        print(
            json.dumps(
                sanitized_payload(args, prompt, media, sources, task, duration),
                indent=2,
                ensure_ascii=False,
            )
        )
        print("Dry run: nothing submitted.")
        return

    if not args.yes:
        if not sys.stdin.isatty():
            raise SystemExit(
                "Refusing to submit without confirmation in a non-interactive shell; pass --yes."
            )
        answer = input("Submit this HappyWan task? [y/N] ").strip().lower()
        if answer not in {"y", "yes"}:
            print("Aborted; nothing submitted.")
            return

    key, key_name = resolve_api_key(args.base_url)
    print(f"Submitting with {key_name}...")
    submitted = submit_task(args.base_url, key, payload)
    task_id = submitted["output"]["task_id"]
    request_id = submitted.get("request_id")
    print(f"  task_id: {task_id}")
    if request_id:
        print(f"  request_id: {request_id}")

    completed = poll_task(args.base_url, key, task_id, args.poll_interval, args.timeout)
    output = completed.get("output", {})
    usage = completed.get("usage", {}) or {}
    video_url = output.get("video_url")
    if not video_url:
        raise SystemExit(f"Task succeeded without a video_url: {json.dumps(completed, ensure_ascii=False)}")

    default_name = {
        "intro": "intro_happywan.mp4",
        "postmatch": "postmatch_happywan.mp4",
    }.get(args.preset, "happywan.mp4")
    default_output = ROOT / "build" / "happywan" / default_name
    output_path = resolve_output(Path(args.output).expanduser() if args.output else default_output, args.overwrite)
    size = download_video(video_url, output_path)
    print(f"Downloaded {output_path} ({human_bytes(size)})")

    last_frame_path = None
    last_frame_bytes = None
    last_frame_url = output.get("last_frame_url")
    if args.return_last_frame and last_frame_url:
        last_frame_path, last_frame_bytes = download_last_frame(last_frame_url, output_path)
        print(f"Downloaded last frame {last_frame_path} ({human_bytes(last_frame_bytes)})")

    probe = probe_video(output_path)
    if probe:
        stream = (probe.get("streams") or [{}])[0]
        fmt = probe.get("format", {})
        print(
            "  file: "
            f"{stream.get('width', '?')}x{stream.get('height', '?')} "
            f"{stream.get('r_frame_rate', '?')} fps "
            f"{fmt.get('duration', '?')}s"
        )

    actual_seconds = usage.get("duration")
    if actual_seconds is not None:
        actual_usd = float(actual_seconds) * est["price_per_second"]
        print(
            f"  usage: {float(actual_seconds):.2f}s billed (list ${actual_usd:.4f}) "
            f"output {usage.get('output_video_duration', '?')}s "
            f"input {usage.get('input_video_duration', '?')}s "
            f"{usage.get('SR', '?')}p {usage.get('ratio', '?')}"
        )
        if "credits" in usage:
            print(f"  credits: {usage['credits']}")
        else:
            print("  credits: not returned by the API; check Token Plan usage details in the console.")
    else:
        print("  usage: not returned; check Token Plan usage details in the console.")

    manifest_path = Path(args.manifest).expanduser() if args.manifest else output_path.with_name(
        f"{output_path.stem}.happywan.json"
    )
    manifest = {
        "created_at": iso_now(),
        "endpoint": args.base_url,
        "model": args.model,
        "task_type": task,
        "prompt": prompt,
        "parameters": payload["parameters"],
        "media": sources,
        "estimate": est,
        "task_id": task_id,
        "request_id": request_id,
        "submitted_at": output.get("submit_time"),
        "completed_at": output.get("end_time"),
        "usage": usage,
        "video_url": video_url,
        "last_frame_url": last_frame_url,
        "last_frame_path": str(last_frame_path) if last_frame_path else None,
        "last_frame_bytes": last_frame_bytes,
        "output": str(output_path),
        "output_bytes": size,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Manifest: {manifest_path}")


if __name__ == "__main__":
    main()