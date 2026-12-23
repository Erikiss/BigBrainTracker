#!/usr/bin/env bash
# Bot-Dateien committen und pushen. Aufruf: commit-state.sh "<Commit-Nachricht>"
set -euo pipefail

branch="${GITHUB_REF_NAME:?GITHUB_REF_NAME fehlt}"
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"

for file in data/seen.json LATEST.md; do
  if [ -e "$file" ]; then git add -- "$file"; fi
done
if git diff --cached --quiet; then
  echo "Keine Änderungen zu committen."
else
  git commit -m "$1"
fi

for attempt in 1 2 3; do
  if git fetch origin "$branch"; then
    if [ "$(git rev-list --count FETCH_HEAD..HEAD)" -eq 0 ]; then
      echo "Alles gepusht."
      exit 0
    fi
    if ! git rebase FETCH_HEAD; then
      git rebase --abort || true
      echo "::error::Stand kollidiert mit $branch; es wurde nichts gepusht."
      exit 1
    fi
    if git push origin "HEAD:refs/heads/$branch"; then
      exit 0
    fi
  fi
  echo "Versuch $attempt fehlgeschlagen."
  if [ "$attempt" -lt 3 ]; then sleep "${RETRY_SLEEP:-5}"; fi
done
echo "::error::Push nach 3 Versuchen fehlgeschlagen."
exit 1
