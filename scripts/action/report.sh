#!/usr/bin/env bash
# Puts the report in the job summary and in one comment on the pull request, updated on every push.
set -euo pipefail

report="$OUT/report.md"
if [ -n "$FILES_URL" ]; then
  sed "s|%FILES_URL%|$FILES_URL|" "$report" > "$report.new"
else
  sed '/%FILES_URL%/d' "$report" > "$report.new"
fi
mv "$report.new" "$report"
cat "$report" >> "$GITHUB_STEP_SUMMARY"

post() {
  local comments="repos/$GITHUB_REPOSITORY/issues/$PR_NUMBER/comments" me old
  # the job's own token has no user to look up: it comments as github-actions[bot]
  if ! me=$(gh api user --jq .login 2>/dev/null); then me='github-actions[bot]'; fi
  old=$(ME="$me" gh api --paginate "$comments?per_page=100" \
    --jq '.[] | select(.user.login == env.ME and (.body | startswith("<!-- fabrouter-ci -->"))) | .id') || return 1
  old=$(head -n 1 <<< "$old")
  if [ -n "$old" ]; then
    gh api --silent -X PATCH "repos/$GITHUB_REPOSITORY/issues/comments/$old" -F "body=@$report"
  elif [ "$CHANGED" != "0" ]; then  # nothing to say about a change that touches no parts
    gh api --silent -X POST "$comments" -F "body=@$report"
  fi
}

if [ "$IN_COMMENT" = "true" ] && [ -n "$PR_NUMBER" ]; then
  if ! post; then
    echo "::warning::FabRouter could not comment on the pull request; the report is in the job summary. The job" \
         "needs 'permissions: pull-requests: write', and pull requests from forks never get it."
  fi
fi
exit "$RESULT"
