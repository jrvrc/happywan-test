#!/usr/bin/env python3
"""Upscale a video with Real-ESRGAN ncnn Vulkan.

The frames are extracted with ffmpeg, upscaled with realesrgan-ncnn-vulkan,
and re-encoded with the original audio. GPU 0 is used by default; pass --gpu 1
to use the CPU (llvmpipe) Vulkan device.

Real-ESRGAN is not bundled. Download the ncnn Vulkan release, unpack it into
.tools/realesrgan/, or point REALESRGAN / --realesrgan at the binary.

Examples:
    python3 upscale_video.py videos/01_action.mp4 -o videos/01_action_4x.mp4 --scale 4
    python3 upscale_video.py in.mp4 -o out.mp4 --scale 2 --target-height 1080
    python3 upscale_video.py in.mp4 --gpu 1 --tile 64 --jobs 1:1:1
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_REALESRGAN = ROOT / ".tools" / "realesrgan" / "realesrgan-ncnn-vulkan"


def run(command: list[str]) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, check=True)


def probe_video(ffprobe: str, path: Path) -> tuple[int, int, str]:
    output = subprocess.check_output(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,r_frame_rate,avg_frame_rate",
            "-of",
            "json",
            str(path),
        ],
        text=True,
    )
    stream = json.loads(output)["streams"][0]
    rate = stream.get("avg_frame_rate") or stream.get("r_frame_rate") or "24/1"
    if rate in {"0/0", "0"}:
        rate = stream.get("r_frame_rate") or "24/1"
    return int(stream["width"]), int(stream["height"]), str(rate)


def probe_output(ffprobe: str, path: Path) -> dict:
    output = subprocess.check_output(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,width,height,r_frame_rate:format=duration,size",
            "-of",
            "json",
            str(path),
        ],
        text=True,
    )
    return json.loads(output)


def resolve_output(path: Path, overwrite: bool) -> Path:
    if not path.exists() or overwrite:
        return path
    stamp = time.strftime("%Y%m%d_%H%M%S")
    return path.with_name(f"{path.stem}_{stamp}{path.suffix}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Upscale a video with Real-ESRGAN ncnn Vulkan.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("input", type=Path, help="Input video.")
    parser.add_argument("-o", "--output", type=Path, help="Output video; defaults to <stem>_<scale>x.mp4.")
    parser.add_argument("--scale", type=int, choices=[2, 3, 4], default=2)
    parser.add_argument(
        "--model",
        default="realesr-animevideov3",
        choices=[
            "realesr-animevideov3",
            "realesrgan-x4plus",
            "realesrgan-x4plus-anime",
        ],
    )
    parser.add_argument("--tile", type=int, default=128, help="Tile size; 0 lets ncnn choose.")
    parser.add_argument("--gpu", default="0", help="Vulkan device index; 1 is usually the CPU (llvmpipe).")
    parser.add_argument("--jobs", default="1:1:1", help="load:proc:save threads.")
    parser.add_argument("--target-height", type=int, help="Optional Lanczos resize after upscaling.")
    parser.add_argument("--crf", type=int, default=18)
    parser.add_argument("--preset", default="medium")
    parser.add_argument("--no-audio", dest="audio", action="store_false", help="Drop the source audio.")
    parser.add_argument("--keep-frames", action="store_true", help="Keep extracted/upscaled frames.")
    parser.add_argument("--workdir", type=Path, help="Frame workspace; defaults to build/upscale/...")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--ffmpeg", default=os.environ.get("FFMPEG", "ffmpeg"))
    parser.add_argument("--ffprobe", default=os.environ.get("FFPROBE", "ffprobe"))
    parser.add_argument(
        "--realesrgan",
        type=Path,
        default=Path(os.environ.get("REALESRGAN", DEFAULT_REALESRGAN)).expanduser(),
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    source = args.input.expanduser().resolve()
    if not source.is_file():
        raise SystemExit(f"Input not found: {source}")
    if not args.realesrgan.is_file():
        raise SystemExit(
            f"Real-ESRGAN not found: {args.realesrgan}\n"
            "Download realesrgan-ncnn-vulkan into .tools/realesrgan/ or set REALESRGAN."
        )
    for tool in (args.ffmpeg, args.ffprobe):
        if not shutil.which(tool):
            raise SystemExit(f"Required tool not found: {tool}")

    width, height, fps = probe_video(args.ffprobe, source)
    default_output = source.with_name(f"{source.stem}_{args.scale}x.mp4")
    output = resolve_output((args.output or default_output).expanduser().resolve(), args.overwrite)
    output.parent.mkdir(parents=True, exist_ok=True)

    print(f"Input : {source}")
    print(f"Source: {width}x{height} @ {fps}")
    print(f"Output: {output}")
    print(f"Model : {args.model} x{args.scale}, tile {args.tile}, GPU {args.gpu}, jobs {args.jobs}")
    if args.target_height:
        print(f"Resize: height {args.target_height} (Lanczos)")

    if args.dry_run:
        print("Dry run: nothing executed.")
        return

    if args.workdir:
        work = args.workdir.expanduser().resolve()
    else:
        parent = ROOT / "build" / "upscale"
        parent.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=f"upscale_{source.stem}_", dir=parent))
    frames = work / "frames"
    upscaled = work / "upscaled"
    for directory in (frames, upscaled):
        directory.mkdir(parents=True, exist_ok=True)

    started = time.time()
    run(
        [
            args.ffmpeg,
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(source),
            "-vsync",
            "0",
            str(frames / "%08d.png"),
        ]
    )
    extracted = len(list(frames.glob("*.png")))
    if extracted == 0:
        raise SystemExit("ffmpeg extracted no frames.")
    print(f"Extracted {extracted} frames to {frames}", flush=True)

    run(
        [
            str(args.realesrgan),
            "-i",
            str(frames),
            "-o",
            str(upscaled),
            "-n",
            args.model,
            "-s",
            str(args.scale),
            "-t",
            str(args.tile),
            "-g",
            str(args.gpu),
            "-j",
            args.jobs,
            "-f",
            "png",
        ]
    )
    produced = len(list(upscaled.glob("*.png")))
    print(f"Upscaled {produced}/{extracted} frames", flush=True)
    if produced < extracted:
        raise SystemExit(f"Real-ESRGAN produced {produced} of {extracted} frames; frames are in {work}")

    command = [
        args.ffmpeg,
        "-y",
        "-loglevel",
        "error",
        "-stats",
        "-framerate",
        fps,
        "-i",
        str(upscaled / "%08d.png"),
        "-i",
        str(source),
        "-map",
        "0:v:0",
    ]
    if args.audio:
        command += ["-map", "1:a?"]
    if args.target_height:
        command += ["-vf", f"scale=-2:{args.target_height}:flags=lanczos"]
    command += [
        "-c:v",
        "libx264",
        "-preset",
        args.preset,
        "-crf",
        str(args.crf),
        "-pix_fmt",
        "yuv420p",
    ]
    if args.audio:
        command += ["-c:a", "copy"]
    command += ["-shortest", "-movflags", "+faststart", str(output)]
    run(command)

    if not args.keep_frames:
        shutil.rmtree(work, ignore_errors=True)

    info = probe_output(args.ffprobe, output)
    elapsed = time.time() - started
    print(f"Done in {elapsed:.1f}s: {output} ({output.stat().st_size / 1e6:.1f} MB)")
    for stream in info.get("streams", []):
        if stream.get("codec_type") == "video":
            print(
                f"  video: {stream.get('codec_name')} "
                f"{stream.get('width')}x{stream.get('height')} {stream.get('r_frame_rate')}"
            )
        elif stream.get("codec_type") == "audio":
            print(f"  audio: {stream.get('codec_name')}")
    print(f"  duration: {info.get('format', {}).get('duration')}s")


if __name__ == "__main__":
    main()