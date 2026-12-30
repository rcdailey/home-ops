#!/usr/bin/env bash
set -euo pipefail

workflow=.github/workflows/claude-review.yaml
labels=$(gh pr view "$PR" --json labels --jq '[.labels[].name]')
has_label() { jq -e --arg l "$1" 'index($l) != null' <<< "$labels" >/dev/null; }

# The claude/review label asks for a full review. It stays on the PR until one runs, so the
# synchronize event of a rebase this job requests still carries the request.
requested=false
if [[ "$ACTION" == labeled ]] || has_label claude/review; then
  requested=true
fi
echo "requested=$requested" >> "$GITHUB_OUTPUT"

# Renovate owns the lifecycle of PRs it auto-merges, so reviewing them changes nothing
if [[ "$requested" != true && "$DRY_RUN" != true ]] \
  && grep -qF '**Automerge**: Enabled' <<< "$(gh pr view "$PR" --json body --jq .body)"; then
  echo "Renovate auto-merges this PR; skipping review"
  exit 0
fi

# A held PR waits for the maintainer's own revisit condition, so new reviews of it go unread
if [[ "$requested" != true && "$DRY_RUN" != true ]] && has_label status/hold; then
  echo "PR is on status/hold; skipping review"
  exit 0
fi

# Other PRs merge while this job runs, and the Claude App compares against the current base branch
git fetch --quiet origin "+refs/heads/${BASE_REF}:refs/remotes/origin/${BASE_REF}"

patch_id=$(git diff "origin/${BASE_REF}...HEAD" | git patch-id --stable | cut -d' ' -f1)
echo "patch_id=$patch_id"

# The Claude App skips the review, and still reports success, when the branch's copy of the
# workflow differs from the default branch. Manual runs use the job token, which has no such check.
reason=""
if [[ "$DRY_RUN" != true ]] && ! git diff --quiet "origin/${BASE_REF}" HEAD -- "$workflow"; then
  fork=$(git merge-base "origin/${BASE_REF}" HEAD)
  if ! git diff --quiet "$fork" HEAD -- "$workflow"; then
    reason="the PR changes \`$workflow\`, and the Claude App reviews only branches whose copy"
    reason+=" matches the default branch"
  elif [[ $(gh pr view "$PR" --json commits --jq '[.commits[].authors[].login]
    | all(. == "renova-chan[bot]" or . == "renovate[bot]")') == true ]]; then
    # Ticking Renovate's rebase checkbox brings the branch up to date and starts a new review. The
    # checkbox discards other authors' commits, so only untouched Renovate branches get it.
    echo "Branch has an outdated $workflow; requesting a Renovate rebase"
    body=$(gh pr view "$PR" --json body --jq .body)
    unchecked='- [ ] <!-- rebase-check -->'
    checked='- [x] <!-- rebase-check -->'
    gh api --method PATCH "repos/{owner}/{repo}/pulls/$PR" --silent \
      -f body="${body/"$unchecked"/"$checked"}"
    echo "rebase=true" >> "$GITHUB_OUTPUT"
    exit 0
  else
    reason="the branch has an outdated \`$workflow\` and commits from other authors, so Renovate"
    reason+=" cannot rebase it; rebasing the branch onto the default branch makes it reviewable"
  fi
fi

{ echo "gate=true"; echo "patch_id=$patch_id"; } >> "$GITHUB_OUTPUT"
if [[ -n "$reason" ]]; then
  echo "Claude cannot review this branch: $reason"
  echo "skip_reason=$reason" >> "$GITHUB_OUTPUT"
  exit 0
fi

prior=""
if [[ "$ACTION" == synchronize && "$requested" != true ]]; then
  prior=$(gh api --method GET --paginate "repos/{owner}/{repo}/issues/$PR/comments" --jq '
    .[] | select(.user.login == "github-actions[bot]") | .body
    | capture("<!-- claude-review (?<s>\\{[^}]*\\}) -->").s' | tail -n 1)
fi
echo "prior=${prior:-none}"
# A rebase that keeps the PR's own patch reuses the prior verdict instead of a new review; the merge
# gate still checks it against the new head. A run without a verdict is reviewed again.
if [[ -n "$prior" ]] && jq -e --arg p "$patch_id" \
  '.patch_id == $p and .verdict != "none"' <<< "$prior" >/dev/null
then
  echo "Patch unchanged since the last review; reusing the verdict"
  jq -c --arg sha "$HEAD_SHA" '{verdict, confidence, reviewed_sha: $sha}' <<< "$prior" \
    | sed 's/^/reused=/' >> "$GITHUB_OUTPUT"
else
  echo "review=true" >> "$GITHUB_OUTPUT"
fi
