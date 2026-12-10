#!/bin/sh
# Start prmap's page on this computer: checks what prmap needs, installs it into .venv the first
# time, and opens the page in your browser. Anything after ./start.sh goes to `prmap serve`
# (for example --port 9000, or --log docs/review-log.md).
set -eu
cd "$(dirname "$0")"

missing() { echo "prmap needs $1. $2" >&2; exit 1; }
command -v git >/dev/null 2>&1 || missing "git" "Install it from https://git-scm.com/downloads"
command -v gh >/dev/null 2>&1 || missing "the GitHub CLI" "Install it from https://cli.github.com, then run: gh auth login"
gh auth status >/dev/null 2>&1 || missing "you to be logged in to GitHub" "Run: gh auth login"

PY=""
for candidate in python3 python3.14 python3.13 python3.12 python3.11 python3.10; do
  if command -v "$candidate" >/dev/null 2>&1 &&
     "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    PY="$candidate"; break
  fi
done
[ -n "$PY" ] || missing "Python 3.10 or newer" "Install it from https://www.python.org/downloads"

stamp=.venv/.prmap-installed
if [ ! -x .venv/bin/prmap ] || [ pyproject.toml -nt "$stamp" ] || [ requirements.txt -nt "$stamp" ]; then
  echo "prmap: installing into .venv (the first time takes about a minute)" >&2
  [ -d .venv ] || "$PY" -m venv .venv
  # The exact versions prmap was tested with, then prmap itself.
  if ! { .venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt &&
         .venv/bin/python -m pip install --disable-pip-version-check --no-deps -e .; } > .venv/prmap-install.log 2>&1; then
    cat .venv/prmap-install.log >&2
    echo "prmap: the install failed; the lines above say why." >&2
    exit 1
  fi
  touch "$stamp"
fi
exec .venv/bin/prmap serve "$@"
