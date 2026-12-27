#!/bin/sh
# Film docs/video/index.html: docs/video/make.sh /path/to/render.mjs [tall]
# render.mjs is video/render.mjs in https://github.com/Rubix982/patternbook (it needs node, ffmpeg and a Chrome);
# img2webp comes with the webp package (brew install webp).
# Writes docs/images/prmap.mp4, and prmap.webp, the moving picture the README shows. With "tall", it writes only
# prmap-tall.mp4 in the current folder: 1080 x 1350, for a feed on a phone.
set -eu
render=${1:?"give the path to patternbook's video/render.mjs"}
here=$(pwd)
cd "$(dirname "$0")/../.."
if [ "${2:-}" = tall ]; then
  exec node "$render" docs/video/index.html --size 1080x1350 --fps 30 --out "$here/prmap-tall.mp4"
fi
tmp=$(mktemp -d)
node "$render" docs/video/index.html --size 1600x1000 --fps 30 --out "$tmp/prmap.mp4"
ffmpeg -y -loglevel error -i "$tmp/prmap.mp4" -c:v libx264 -preset slow -crf 26 -pix_fmt yuv420p -movflags +faststart docs/images/prmap.mp4
ffmpeg -y -loglevel error -i "$tmp/prmap.mp4" -vf "fps=12.5,scale=1000:-2:flags=lanczos" "$tmp/f%04d.png"
img2webp -loop 0 -mixed -kmin 0 -kmax 1000 -d 80 -lossy -q 45 -m 4 "$tmp"/f*.png -o docs/images/prmap.webp
rm -r "$tmp"
ls -l docs/images/prmap.mp4 docs/images/prmap.webp
