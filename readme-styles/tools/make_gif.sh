#!/usr/bin/env bash
# Build a README GIF from a page that defines window.renderAt(t, frame).
#   readme-styles/tools/make_gif.sh PAGE.html OUT.gif [FPS] [DUR] [START] [WORKDIR]
# Defaults: 20 fps, 12 s loop, first frame = moment 3.8 s (the intro's finished hero), 2x.
#   intro:  make_gif.sh ../intro/intro-xai.html ../img/intro-xai.gif
# One palette for all frames and sierra2_4a dithering only inside changed rectangles,
# so the static parts do not shimmer between frames.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
page="$(realpath "$1")"; out="$(realpath -m "$2")"
fps="${3:-20}"; dur="${4:-12}"; start="${5:-3.8}"; work="${6:-$(mktemp -d)}"
rm -rf "$work/frames"
node "$here/capture.mjs" "$page" "$work/frames" --fps "$fps" --dur "$dur" --start "$start" --scale 2
ffmpeg -v error -y -framerate "$fps" -i "$work/frames/f%04d.png" -vf "palettegen=max_colors=256:stats_mode=full" "$work/palette.png"
ffmpeg -v error -y -framerate "$fps" -i "$work/frames/f%04d.png" -i "$work/palette.png" \
  -lavfi "[0:v][1:v]paletteuse=dither=sierra2_4a:diff_mode=rectangle" -loop 0 "$out"
ls -la "$out"
