#!/usr/bin/env bash
# Generate the four demo clips plus the first half of the seamless-join demo.
# Requires TOKEN_PLAN_API_KEY (or ANTHROPIC_AUTH_TOKEN / DASHSCOPE_API_KEY).
set -u
cd "$(dirname "$0")"
mkdir -p videos/raw manifests logs

launch() {
  local name="$1"; shift
  python3 -u happywan.py "$@" > "logs/${name}.log" 2>&1 &
  echo "launched $name (pid $!) -> logs/${name}.log"
}

launch 01_action \
  --prompt-file prompts/01_action.txt --resolution 480P --duration 45 --ratio 16:9 \
  --yes --output videos/raw/01_action_480p_45s.mp4 \
  --manifest manifests/01_action_480p_45s.json --poll-interval 10 --timeout 3600

launch 02_nature \
  --prompt-file prompts/02_nature.txt --resolution 480P --duration 45 --ratio 16:9 \
  --yes --output videos/raw/02_nature_480p_45s.mp4 \
  --manifest manifests/02_nature_480p_45s.json --poll-interval 10 --timeout 3600

launch 03_explainer \
  --prompt-file prompts/03_explainer_turbofan.txt --resolution 480P --duration 45 --ratio 16:9 \
  --yes --output videos/raw/03_explainer_480p_45s.mp4 \
  --manifest manifests/03_explainer_480p_45s.json --poll-interval 10 --timeout 3600

launch 04_music \
  --prompt-file prompts/04_music_video.txt --resolution 480P --duration 45 --ratio 16:9 \
  --yes --output videos/raw/04_music_480p_45s.mp4 \
  --manifest manifests/04_music_480p_45s.json --poll-interval 10 --timeout 3600

launch 05_join_part1 \
  --prompt-file prompts/05_join_part1.txt --resolution 480P --duration 22 --ratio 16:9 \
  --return-last-frame --yes --output videos/raw/05_join_part1_480p_22s.mp4 \
  --manifest manifests/05_join_part1_480p_22s.json --poll-interval 10 --timeout 3600

wait
echo "all generations finished; see videos/raw/"
