#!/usr/bin/env bash
# Build the README intro GIF from intro/intro-xai.html.
#   readme-styles/tools/make_gif.sh OUT.gif [WORKDIR]
# 20 fps, 12 s loop, 2x (1676x944), first frame = the finished hero at 3.8 s.
# One palette for all frames and sierra2_4a dithering only inside changed rectangles,
# so the static glow does not shimmer between frames.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
out="$(realpath -m "$1")"; work="${2:-$(mktemp -d)}"
rm -rf "$work/frames"
node "$here/capture.mjs" "$here/../intro/intro-xai.html" "$work/frames" --fps 20 --dur 12 --start 3.8 --scale 2
ffmpeg -v error -y -framerate 20 -i "$work/frames/f%04d.png" -vf "palettegen=max_colors=256:stats_mode=full" "$work/palette.png"
ffmpeg -v error -y -framerate 20 -i "$work/frames/f%04d.png" -i "$work/palette.png" \
  -lavfi "[0:v][1:v]paletteuse=dither=sierra2_4a:diff_mode=rectangle" -loop 0 "$out"
ls -la "$out"
