#!/usr/bin/env bash
# Checks the parts, comparing with the base of the pull request when there is one.
set -euo pipefail
cd "$GITHUB_WORKSPACE"

out=$(mktemp -d "$RUNNER_TEMP/fabrouter-out.XXXXXX")
args=(ci --root . --out "$out" --files-url '%FILES_URL%'
      --country "$IN_COUNTRY" --quantity "$IN_QUANTITY" --process "$IN_PROCESS" --fail-on "$IN_FAIL_ON")
if [ -n "$IN_MATERIAL" ]; then args+=(--material "$IN_MATERIAL"); fi

base_dir=""
if [ -n "$PR_BASE" ]; then
  base=$PR_BASE
  # GitHub checks out the pull request already merged into its base: that merge's first parent is the exact base,
  # even when the base branch moved on. It can be read without the parent itself being there (a shallow clone).
  if [ "$(git rev-parse HEAD)" = "$GITHUB_SHA" ]; then
    parent=$(git cat-file -p HEAD | sed -n -e '/^$/q' -e 's/^parent //p' | head -n 1)
    base=${parent:-$base}
  fi
  base_dir="$out/base"
  if { git cat-file -e "$base^{commit}" 2>/dev/null || git fetch --quiet --no-tags --depth=1 origin "$base"; } \
      && git worktree add --quiet --detach "$base_dir" "$base"; then
    args+=(--base "$base_dir")
  else
    echo "::warning::FabRouter could not read the base of this pull request, so nothing is compared with it."
    base_dir=""
  fi
fi

result=0
"$RUNNER_TEMP/fabrouter-venv/bin/fabrouter" "${args[@]}" || result=$?
if [ -n "$base_dir" ]; then git worktree remove --force "$base_dir"; fi
if [ ! -f "$out/summary.json" ]; then
  echo "::error::FabRouter could not run the check (see the log above)."
  exit 1
fi

{
  echo "out=$out"
  echo "result=$result"
  if [ -n "$(find "$out/files" -type f -print -quit 2>/dev/null)" ]; then echo "has_files=true"; fi
  "$RUNNER_TEMP/fabrouter-venv/bin/python" -c \
    'import json, sys; [print(f"{k}={v}") for k, v in json.load(open(sys.argv[1])).items()]' "$out/summary.json"
} >> "$GITHUB_OUTPUT"
