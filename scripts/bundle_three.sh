#!/bin/sh
# Rebuild prmap/static/three.js: the parts of three.js that prmap/static/app.js imports, bundled and
# minified from the npm package. Needs Node and npm; works in a temporary folder.
set -eu
THREE=0.187.0
ESBUILD=0.28.2
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cd "$WORK"
npm init -y >/dev/null
npm install --silent "three@$THREE" "esbuild@$ESBUILD"
NAMES=$(python3 - "$ROOT/prmap/static/app.js" <<'PY'
import re, sys
src = open(sys.argv[1]).read()
block = re.search(r'import \{(.*?)\} from "\./three\.js";', src, re.S).group(1)
addons = {"OrbitControls", "CSS2DObject", "CSS2DRenderer", "RoundedBoxGeometry"}
print(", ".join(n.strip() for n in block.split(",") if n.strip() and n.strip() not in addons))
PY
)
cat > entry.js <<JS
export { $NAMES } from "three";
export { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
export { CSS2DObject, CSS2DRenderer } from "three/examples/jsm/renderers/CSS2DRenderer.js";
export { RoundedBoxGeometry } from "three/examples/jsm/geometries/RoundedBoxGeometry.js";
JS
npx esbuild entry.js --bundle --format=esm --minify --legal-comments=inline --target=es2020 --outfile=three.js
{
  printf '// three.js %s (https://threejs.org), MIT licence: see THREE-LICENSE.txt. Only the parts prmap uses,\n' "$THREE"
  printf '// bundled and minified with esbuild %s from the npm package; rebuilt by scripts/bundle_three.sh.\n' "$ESBUILD"
  cat three.js
} > "$ROOT/prmap/static/three.js"
cp node_modules/three/LICENSE "$ROOT/prmap/static/THREE-LICENSE.txt"
echo "wrote $ROOT/prmap/static/three.js"
