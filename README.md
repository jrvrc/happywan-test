# HappyWan demo videos — reproduce them yourself

This repo has everything you need to generate the four demo videos from text:

1. **Generate** 45-second clips with Alibaba's HappyWan video model.
2. **Upscale** each clip 4× with Real-ESRGAN.
3. **Join** them into a single video with ffmpeg.

The prompts for every clip are in [`prompts/`](prompts/). No videos are stored
here — they are large; you generate your own.

## What's inside

| File | Purpose |
| --- | --- |
| `happywan.py` | Sends a text prompt to HappyWan, polls the task, downloads the MP4. |
| `upscale_video.py` | Extracts frames with ffmpeg, upscales them with Real-ESRGAN, re-encodes with audio. |
| `generate_all.sh` | Runs all five generations in parallel. |
| `prompts/` | The exact prompts used for the demo clips. |

## Requirements

- Python 3.9+ and `requests` (`pip install requests`)
- `ffmpeg` and `ffprobe` on your PATH
- An Alibaba Cloud Model Studio **Token Plan** API key
- Optional, for upscaling: the Real-ESRGAN ncnn Vulkan binary

## 1. Set your API key

Never commit your key. Export it in your shell:

```bash
export TOKEN_PLAN_API_KEY=sk-sp-...
```

`ANTHROPIC_AUTH_TOKEN` and `DASHSCOPE_API_KEY` are also accepted.

## 2. Generate a clip

```bash
python3 happywan.py \
  --prompt-file prompts/01_action.txt \
  --resolution 480P --duration 45 --ratio 16:9 \
  --output videos/raw/01_action_480p_45s.mp4
```

Before spending anything the script prints the resolution, duration and
estimated list price, then asks you to confirm. At 480p the price is
**$0.05 per video second**, so a 45 s clip costs about **$2.25**. Add `--yes`
to skip the prompt or `--dry-run` to see the request without submitting.

The script writes a matching `.happywan.json` manifest next to the output with
the prompt, parameters, task id and usage.

### Generate everything

```bash
chmod +x generate_all.sh
./generate_all.sh
```

This launches the four main clips and the first half of the seamless-join demo.
Progress is written to `logs/`.

### Prompts

| Prompt | Scene |
| --- | --- |
| `01_action.txt` | Rooftop chase in a rain-soaked neon city |
| `02_nature.txt` | Old-growth redwood forest wildlife at sunrise |
| `03_explainer_turbofan.txt` | 3D cutaway explainer of a turbofan engine |
| `04_music_video.txt` | Retro-futuristic synthwave music video |
| `05_join_part1.txt` / `05_join_part2.txt` | Two halves of one continuous FPV drone shot |

Different prompts, durations and aspect ratios are fine — see
`python3 happywan.py --help`.

## 3. Upscale 4×

Real-ESRGAN is not bundled. Download the **realesrgan-ncnn-vulkan** release,
unpack it into `.tools/realesrgan/`, or point `REALESRGAN` at the binary:

```bash
export REALESRGAN=/path/to/realesrgan-ncnn-vulkan
```

Then upscale a clip:

```bash
python3 upscale_video.py videos/raw/01_action_480p_45s.mp4 \
  --scale 4 --tile 128 --jobs 2:4:2 --preset medium --crf 18 \
  -o videos/upscaled_4x/01_action_480p_45s_4x.mp4
```

A 854×480 source becomes 3416×1920. Use `--gpu 1` to fall back to the CPU if
your GPU runs out of memory. Add `--target-height 2160` for a true 4K master.

## 4. Join the clips

Once the clips are upscaled, concatenate them in order:

```bash
cd videos/upscaled_4x
printf "file '%s'\n" 01_action_480p_45s_4x.mp4 02_nature_480p_45s_4x.mp4 \
  03_explainer_480p_45s_4x.mp4 04_music_480p_45s_4x.mp4 > list.txt

ffmpeg -y -f concat -safe 0 -i list.txt \
  -c:v libx264 -preset medium -crf 16 -pix_fmt yuv420p \
  -c:a aac -b:a 320k -movflags +faststart \
  ../joined/happywan_join_01-04_4x.mp4
```

For the seamless drone join, generate `05_join_part1` (with `--return-last-frame`),
then feed its last frame to part 2 as the first frame:

```bash
python3 happywan.py \
  --prompt-file prompts/05_join_part2.txt \
  --first-frame videos/raw/05_join_part1_480p_22s_last_frame.jpg \
  --resolution 480P --duration 23 --ratio 16:9 \
  --output videos/raw/05_join_part2_480p_23s.mp4
```

## How much does it cost?

HappyWan bills per generated video second, not per LLM token:

| Resolution | Price per second |
| --- | --- |
| 480P | $0.05 |
| 720P | $0.10 |
| 1080P | $0.20 |

The four 45 s demo clips therefore cost about **$2.25 each** when generated at
480P with no upscaling. The 4× Real-ESRGAN pass then runs locally on your own
machine, so it adds no API cost. Compared with generating natively at 1080P
($0.20/s, about **$9.00** for 45 s), upscaling locally saves roughly **$6.75 per
video** — about **$27** across the four clips — and the upscaled output
(3416×1920) is even larger than native 1080P. Your actual Token Plan credits are
settled by Alibaba and may differ.

## License

Scripts: MIT. Prompts and generated media: use them however you like.
