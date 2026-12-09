#!/usr/bin/env bash
# Lint, then install a copy of the repo into a throwaway $HOME and check its links with doctor.
set -euo pipefail
cd "$(dirname "$0")"

files() { git ls-files -z "$@" | while IFS= read -r -d '' f; do if [[ -e $f || -L $f ]]; then printf '%s\0' "$f"; fi; done; }

echo "== shellcheck"
files | xargs -0 grep -lE '^#!/(usr/bin/env |bin/)(ba)?sh' | xargs shellcheck -S warning

echo "== ruff"
{ files '*.py' | tr '\0' '\n'; files | xargs -0 grep -lE '^#!/usr/bin/env python'; } | sort -u \
  | xargs uvx ruff check --isolated -q --select E9,F

echo "== json"
files '*.json' ':!vscode/' | while IFS= read -r -d '' f; do jq empty "$f" 2>/dev/null || { echo "bad JSON: $f"; exit 1; }; done

echo "== pi extensions"
if command -v pi >/dev/null; then out="$(node pi/tests/e2e.mjs 2>&1)" || { echo "$out"; exit 1; }; echo "$out" | tail -1; else echo "pi not installed, skipping"; fi

echo "== tp"
if command -v tmux >/dev/null; then python3 config/tp/test_tp.py; else echo "tmux not installed, skipping"; fi

echo "== sandbox install"
sandbox="$(mktemp -d)"
trap 'rm -rf "$sandbox"' EXIT
files -co --exclude-standard | rsync -a --from0 --files-from=- . "$sandbox/repo"
mkdir -p "$sandbox/repo/.git/info"
export HOME="$sandbox/home" DOTFILES_SANDBOX=1
run() {
  local log="$sandbox/$1.log"; shift
  "$sandbox/repo/install.sh" "$@" >"$log" 2>&1 || { cat "$log"; exit 1; }
}
run first link --with-work
run second link
grep -q '^0 change(s), 0 failure(s)' "$sandbox/second.log" || { echo "second run was not a no-op:"; cat "$sandbox/second.log"; exit 1; }
run doctor doctor
echo "verify: ok ($(grep -c '·' "$sandbox/doctor.log") checks clear)"
