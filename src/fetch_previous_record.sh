#!/bin/bash
# Fetch the escalation record (#87) the last scheduled run of `scheduled.yml` uploaded, using
# only `gh` and the workflow's default token. Usage: fetch_previous_record.sh OUTDIR
# Needs GH_TOKEN, GITHUB_REPOSITORY and GITHUB_RUN_ID (all set by the workflow). It tries ONLY
# the newest earlier scheduled run on main (a failed run included: the artifact is uploaded with
# `if: always()`). If that run left no record (timed out, crashed, artifact expired) there is no
# previous run: walking back to an older record would call a request "two runs in a row" that
# the newest run never made. Never fails: no record is "no previous run", which
# enumerate_kpm.py reports as a ::notice. OUTDIR/record.json exists only when one was found.
out="${1:?usage: fetch_previous_record.sh OUTDIR}"
name="source-manifest-record"
mkdir -p "$out"
if ! ids=$(gh run list -R "$GITHUB_REPOSITORY" --workflow scheduled.yml --event schedule \
      --branch main --status completed --limit 10 --json databaseId -q '.[].databaseId'); then
  echo "::notice title=source-manifest escalation::could not list earlier runs; treated as no previous run"
  exit 0
fi
for id in $ids; do
  [ "$id" = "$GITHUB_RUN_ID" ] && continue
  if gh run download "$id" -R "$GITHUB_REPOSITORY" -n "$name" -D "$out" >/dev/null 2>&1 \
      && [ -f "$out/record.json" ]; then
    echo "previous record: run $id"
    exit 0
  fi
  break
done
echo "::notice title=source-manifest escalation::the newest earlier scheduled run has no record (first run, or its artifact expired or was never uploaded); treated as no previous run"
exit 0
