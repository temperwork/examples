#!/usr/bin/env bash
# The temperwork judge check for any CI that runs bash: run a pipeline on a holdout, judge its
# output, read the judge run's scores, then fail or flag on them (https://temperwork.com/developers/judge-in-ci).
#
#   TW_KEY=tw_... PIPELINE=pl-... JUDGE=pl-... RUN=$CI_PIPELINE_ID ./gate.sh
#
# Optional: INPUT (default holdout), TW_URL, and the thresholds (0 to 1, each unchecked if unset):
# MIN_SCORE fails on the overall score, MIN_FILE_SCORE fails on any file's score, FLAG_FILE_SCORE
# only lists files below it. Needs curl and jq. Safe to re-run with the same RUN: nothing is started twice.
set -euo pipefail
API=${TW_URL:-https://temperwork.com}/v1
INPUT=${INPUT:-holdout}
OUT=$INPUT-$RUN       # the pipeline run's output name: it writes $OUT-<its tag>, read from the run below
TMP=$(mktemp -d)

# call METHOD PATH [BODY] [IDEMPOTENCY-KEY]: prints the answer's JSON. A 429, a 503 or a dropped
# connection is tried again, after the Retry-After it asked for (a start too: its Idempotency-Key
# means a retry never starts a second run), and so is the scores' 409 while the judgement is read
# back. Anything else stops the build with the API's message.
call() {
  local method=$1 path=$2 body=${3:-} key=${4:-} n code wait
  local args=(-s -o "$TMP/body" -D "$TMP/head" -w '%{http_code}' -X "$method" -H "Authorization: Bearer $TW_KEY")
  if [ -n "$body" ]; then args+=(-H 'Content-Type: application/json' -d "$body"); fi
  if [ -n "$key" ]; then args+=(-H "Idempotency-Key: $key"); fi
  for n in 1 2 3 4 5 6; do
    code=$(curl "${args[@]}" "$API$path") || code=000
    case $code in
      2??) cat "$TMP/body"; return 0 ;;
      000|429|503) ;;
      409) [[ $path == */scores* ]] || break ;;
      *) break ;;
    esac
    wait=$(grep -i '^retry-after:' "$TMP/head" 2>/dev/null | tr -dc '0-9' || true)
    sleep "${wait:-$((n * 5))}"
  done
  echo "$method $path: $code $(jq -r '.error.message // empty' "$TMP/body" 2>/dev/null || true)" >&2
  return 1
}

# wait_for ID: until the run has finished (each call waits up to 25 seconds); fails unless it
# succeeded, or after an hour
wait_for() {
  local deadline=$(( $(date +%s) + 3600 )) status
  while :; do
    status=$(call GET "/executions/$1?wait=25" | jq -r .status)
    case $status in
      succeeded) return 0 ;;
      failed|stopped|interrupted|partial) echo "run $1 ended $status" >&2; return 1 ;;
    esac
    if [ "$(date +%s)" -ge "$deadline" ]; then echo "run $1 is still $status after an hour" >&2; return 1; fi
  done
}

# 1. run the pipeline on the holdout
RUN_REC=$(call POST /executions "$(jq -nc --arg p "$PIPELINE" --arg i "$INPUT" --arg o "$OUT" \
  '{pipeline_id: $p, data: {input: $i, output: $o}}')" "run-$RUN")
EX=$(echo "$RUN_REC" | jq -r .execution_id)
OUT=$(echo "$RUN_REC" | jq -r '.outputs[-1]')   # each run writes a dataset of its own
wait_for "$EX"

# 2. judge what it made
JX=$(call POST /executions "$(jq -nc --arg j "$JUDGE" --arg o "$OUT" \
  '{type: "judge", pipeline_id: $j, data: {input: $o}}')" "judge-$RUN" | jq -r .execution_id)
wait_for "$JX"

# 3. the scores of this judge run, then the check: fail on the overall score or any file's, flag the rest
call GET "/executions/$JX/scores?limit=200" > "$TMP/scores.json"
while CUR=$(jq -r '.next_cursor // empty' "$TMP/scores.json") && [ -n "$CUR" ]; do   # every page of files
  call GET "/executions/$JX/scores?limit=200&cursor=$CUR" > "$TMP/page.json"
  jq -s '.[0] + {files: (.[0].files + .[1].files), next_cursor: .[1].next_cursor}' "$TMP/scores.json" "$TMP/page.json" > "$TMP/all.json"
  mv "$TMP/all.json" "$TMP/scores.json"
done
jq -r '.steps[]? | "step \(.name): \(.score // "not scored")"' "$TMP/scores.json"
echo "score $(jq -r .score "$TMP/scores.json") over $(jq -r .files_count "$TMP/scores.json") files"
echo "results: ${TW_URL:-https://temperwork.com}/app/execution/$JX"
jq -r --arg flag "${FLAG_FILE_SCORE:-}" \
  '.files[] | select($flag != "" and .score < ($flag | tonumber)) | "flagged: \(.file) \(.score)"' "$TMP/scores.json"
FAILS=$(jq -r --arg min "${MIN_SCORE:-}" --arg minf "${MIN_FILE_SCORE:-}" '
  (if $min != "" and .score < ($min | tonumber) then ["overall score \(.score) is below \($min)"] else [] end)
  + [.files[] | select($minf != "" and .score < ($minf | tonumber)) | "\(.file): score \(.score) is below \($minf)"]
  | .[]' "$TMP/scores.json")
if [ -n "$FAILS" ]; then
  echo "$FAILS" >&2
  exit 1
fi
echo passed
