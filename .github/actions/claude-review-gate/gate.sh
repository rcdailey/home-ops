#!/usr/bin/env bash
set -euo pipefail

# Manual runs only print the gate's actions
gh() {
  if [[ "$DRY_RUN" == true && "$1 $2" != "pr view" ]]; then
    echo "dry run: gh $*"
  else
    command gh "$@"
  fi
}
# Missing or unparsable output counts as no verdict
field() { jq -r --arg k "$1" '.[$k] // ""' <<< "$OUTPUT" 2>/dev/null || true; }
verdict=$(field verdict)
confidence=$(field confidence)
reviewed_sha=$(field reviewed_sha)
pr_json=$(gh pr view "$PR" --json headRefOid,labels)
head=$(jq -r .headRefOid <<< "$pr_json")
held=$(jq -r '[.labels[].name]
  | map(select(. == "type/major" or . == "risk/high" or . == "status/hold"))
  | length' <<< "$pr_json")
echo "verdict=${verdict:-none} confidence=${confidence:-none} reviewed=${reviewed_sha:-none}"
echo "head=$head held_labels=$held"

# The record replaces the previous one only when this job reviewed or could not review the patch;
# a reused verdict keeps the record it came from
if [[ "$REVIEWED" == true || -n "$SKIP_REASON" ]]; then
  marker=$(jq -nc --arg p "$PATCH_ID" --arg v "${verdict:-none}" \
    --arg c "${confidence:-none}" '{patch_id: $p, verdict: $v, confidence: $c}')
  if [[ -n "$verdict" ]]; then
    text="Claude review of patch \`$PATCH_ID\`: verdict $verdict, confidence $confidence."
    text+=" Rebases that keep this patch reuse this verdict."
  elif [[ -n "$SKIP_REASON" ]]; then
    text="Claude cannot review patch \`$PATCH_ID\`: $SKIP_REASON."
  else
    failed=$(jq -r '[to_entries[] | select(.value.outcome == "failure") | .key] | join(", ")' \
      <<< "$STEPS")
    text="Claude returned no review of patch \`$PATCH_ID\`"
    [[ -n "$failed" ]] && text+=" because these steps failed: $failed"
    run_url="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"
    text+=" ([run]($run_url)). Adding the \`claude/review\` label runs the review again."
  fi
  {
    echo "record<<EOF_RECORD"
    echo "<!-- claude-review $marker -->"
    echo "$text"
    echo "EOF_RECORD"
  } >> "$GITHUB_OUTPUT"
fi

result="verdict ${verdict:-none}, confidence ${confidence:-none}"
if [[ "$verdict" == safe && "$confidence" == high && "$reviewed_sha" == "$head" && "$held" == 0 ]]
then
  # Concurrent merges into the base branch reset every open PR's merge state to UNKNOWN and fail
  # in-flight merges, so the gate retries. It picks direct merge or auto-merge from the state it
  # read: GitHub rejects auto-merge for an already-mergeable PR, and gh makes the same choice from
  # its own, possibly UNKNOWN, read.
  state=UNKNOWN
  for attempt in {1..5}; do
    for _ in {1..12}; do
      state=$(gh pr view "$PR" --json mergeStateStatus --jq .mergeStateStatus)
      [[ "$state" != UNKNOWN ]] && break
      sleep 5
    done
    echo "attempt=$attempt merge_state=$state"
    case "$state" in
      CLEAN | HAS_HOOKS | UNSTABLE) mode=() ;;
      DIRTY) result="$result, merge conflict" && break ;;
      *) mode=(--auto) ;;
    esac
    if gh pr merge "$PR" "${mode[@]}" --squash --match-head-commit "$head"; then
      if jq -e '[.labels[].name] | index("claude/needs-review")' <<< "$pr_json" >/dev/null; then
        gh pr edit "$PR" --remove-label claude/needs-review
      fi
      exit 0
    fi
    sleep 10
  done
  [[ "$state" == DIRTY ]] || result="$result, merge failed"
fi

echo "needs review: $result"
gh pr edit "$PR" --add-label claude/needs-review
