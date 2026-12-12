"""oregon-kpm#87, wiring: the weekly source-manifest job carries the escalation record.

`enumerate_kpm.py --check` can write and read a record (see test_enumerate_escalation.py), but
nothing escalates unless the job hands last week's record to this week's run. The record travels
as a workflow ARTIFACT (a cache is evicted after 7 days, and a weekly job sits at that limit),
fetched with `gh` and the default token from ONLY the newest earlier scheduled run on main.

Two seams: the parsed workflow file (what it must keep doing, with mutants proving each rule
can fail) and `src/fetch_previous_record.sh` run for real with a fake `gh` on PATH. No network.
"""
from __future__ import annotations

import copy
import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "scheduled.yml"
SCRIPT = ROOT / "src" / "fetch_previous_record.sh"
SCHEDULE_ONLY = "github.event_name == 'schedule'"


def _conjuncts(step):
    """A step's `if` split on `&&`, each part whole, so a part must BE `always()` or the schedule
    test (a substring match would accept `!always()` or `... || true`)."""
    text = " ".join(str(step.get("if", "")).replace("${{", " ").replace("}}", " ").split())
    return [p.strip() for p in text.split("&&")]


def _norm(path):
    """A workflow path with the two spellings of the runner temp folder made equal, quotes dropped."""
    return str(path).replace("${{ runner.temp }}", "$RUNNER_TEMP").replace('"', "").strip()


def record_wiring_problems(wf, script_text=None):
    """What is wrong with how the job that runs `enumerate_kpm.py --check` carries the record."""
    jobs = [j for j in wf["jobs"].values()
            if any("src/enumerate_kpm.py" in (s.get("run") or "") for s in j.get("steps", []))]
    if not jobs:
        return ["no job runs src/enumerate_kpm.py"]
    steps = jobs[0]["steps"]
    at = next(i for i, s in enumerate(steps) if "src/enumerate_kpm.py" in (s.get("run") or ""))
    run = steps[at]["run"]
    bad = []
    for flag in ("--previous-record", "--record-out"):
        if flag not in run:
            bad.append(f"the check step does not pass {flag}")
    fetch = [s for s in steps[:at] if "fetch_previous_record.sh" in (s.get("run") or "")]
    save = [s for s in steps[at + 1:] if "actions/upload-artifact" in (s.get("uses") or "")]
    if not fetch:
        bad.append("no step before the check runs src/fetch_previous_record.sh")
    if not save:
        bad.append("no step after the check uploads the record")
    elif "always()" not in _conjuncts(save[0]):
        bad.append("the upload has no `if: always()`")
    for what, found in (("restore", fetch), ("upload", save)):
        if found and SCHEDULE_ONLY not in _conjuncts(found[0]):
            bad.append(f"the {what} step is not limited to the schedule event")
    # The two halves must meet: what the script downloads is what the upload names, and the
    # folders agree. A rename on one side would silently stop the escalation from ever firing.
    script_text = SCRIPT.read_text() if script_text is None else script_text
    named = re.search(r'^name="([^"]+)"', script_text, re.M)
    if save:
        with_ = save[0].get("with") or {}
        if not named or with_.get("name") != named.group(1):
            bad.append("the upload's artifact name is not the one the fetch script downloads")
        if with_.get("if-no-files-found") != "ignore":
            bad.append("the upload does not ignore a missing record (`if-no-files-found: ignore`)")
        out = re.search(r"--record-out(?:\s+|=)(\S+)", run)
        if out and _norm(out.group(1)) != _norm(with_.get("path", "")):
            bad.append("the upload path is not the check's --record-out")
    if fetch:
        folder = re.search(r"fetch_previous_record\.sh\s+(\S+)", fetch[0]["run"])
        prev = re.search(r"--previous-record(?:\s+|=)(\S+)", run)
        if folder and prev and _norm(prev.group(1)) != _norm(folder.group(1)) + "/record.json":
            bad.append("the check's --previous-record is not record.json in the fetch folder")
    perms = jobs[0].get("permissions") or {}
    if perms.get("actions") != "read":
        bad.append("the job lacks `actions: read`")
    return bad


# ---- the real workflow ---------------------------------------------------------------------

def test_the_real_workflow_is_wired():
    assert record_wiring_problems(yaml.safe_load(WORKFLOW.read_text())) == []


def test_the_record_lives_outside_the_checkout():
    wf = yaml.safe_load(WORKFLOW.read_text())
    text = json.dumps(wf)
    assert "RUNNER_TEMP" in text or "runner.temp" in text
    assert "--record-out record" not in text and "--record-out ./" not in text


# ---- mutants: each rule can fail ----------------------------------------------------------

GOOD = {"jobs": {"source-manifest": {"permissions": {"contents": "read", "actions": "read"}, "steps": [
    {"uses": "actions/checkout@v4"},
    {"name": "restore", "if": SCHEDULE_ONLY, "run": 'bash src/fetch_previous_record.sh "$RUNNER_TEMP/p"'},
    {"name": "check", "run": 'python3 src/enumerate_kpm.py --check --previous-record "$RUNNER_TEMP/p/record.json" --record-out "$RUNNER_TEMP/o/record.json"'},
    {"uses": "actions/upload-artifact@v7", "if": f"always() && {SCHEDULE_ONLY}",
     "with": {"name": "source-manifest-record", "path": "${{ runner.temp }}/o/record.json", "if-no-files-found": "ignore"}},
]}}}


def _mutant(mutate):
    wf = copy.deepcopy(GOOD)
    mutate(wf["jobs"]["source-manifest"])
    return record_wiring_problems(wf)


def test_good_shape_has_no_problems():
    assert record_wiring_problems(GOOD) == []


@pytest.mark.parametrize("name,mutate,word", [
    ("no previous flag", lambda j: j["steps"][2].update(run=j["steps"][2]["run"].replace('--previous-record "$RUNNER_TEMP/p/record.json"', "")), "--previous-record"),
    ("no record-out flag", lambda j: j["steps"][2].update(run=j["steps"][2]["run"].replace('--record-out "$RUNNER_TEMP/o/record.json"', "")), "--record-out"),
    ("no restore", lambda j: j["steps"].pop(1), "fetch_previous_record"),
    ("restore after check", lambda j: j["steps"].insert(3, j["steps"].pop(1)), "fetch_previous_record"),
    ("no always", lambda j: j["steps"][3].update({"if": SCHEDULE_ONLY}), "always()"),
    ("negated always", lambda j: j["steps"][3].update({"if": f"!always() && {SCHEDULE_ONLY}"}), "always()"),
    ("no upload", lambda j: j["steps"].pop(3), "uploads the record"),
    ("restore on every event", lambda j: j["steps"][1].pop("if"), "restore step is not limited"),
    ("restore if true", lambda j: j["steps"][1].update({"if": f"{SCHEDULE_ONLY} || true"}), "restore step is not limited"),
    ("upload on every event", lambda j: j["steps"][3].update({"if": "always()"}), "upload step is not limited"),
    ("upload under another name", lambda j: j["steps"][3]["with"].update(name="other"), "artifact name"),
    ("upload path differs", lambda j: j["steps"][3]["with"].update(path="${{ runner.temp }}/x/record.json"), "--record-out"),
    ("missing record is an error", lambda j: j["steps"][3]["with"].update({"if-no-files-found": "error"}), "ignore"),
    ("previous record elsewhere", lambda j: j["steps"][2].update(run=j["steps"][2]["run"].replace("/p/record.json", "/q/record.json")), "--previous-record"),
    ("record-out spelled with = and pointing elsewhere", lambda j: j["steps"][2].update(run=j["steps"][2]["run"].replace('--record-out "$RUNNER_TEMP/o/record.json"', '--record-out="$RUNNER_TEMP/x/record.json"')), "--record-out"),
    ("previous record spelled with = in another folder", lambda j: j["steps"][2].update(run=j["steps"][2]["run"].replace('--previous-record "$RUNNER_TEMP/p/record.json"', '--previous-record="$RUNNER_TEMP/q/record.json"')), "--previous-record"),
    ("no actions read", lambda j: j.pop("permissions"), "actions: read"),
])
def test_mutant_is_caught(name, mutate, word):
    found = _mutant(mutate)
    assert len(found) == 1 and word in found[0], found


def test_a_renamed_artifact_in_the_script_is_caught():
    text = SCRIPT.read_text().replace('name="source-manifest-record"', 'name="renamed"')
    assert text != SCRIPT.read_text()
    wf = yaml.safe_load(WORKFLOW.read_text())
    found = record_wiring_problems(wf, script_text=text)
    assert len(found) == 1 and "artifact name" in found[0], found


# ---- the fetch script, with a fake gh ------------------------------------------------------

FAKE_GH = r'''#!/bin/bash
echo "$*" >> "$FAKE_LOG"
if [ "$1 $2" = "run list" ]; then
  [ -n "$FAKE_LIST_FAILS" ] && { echo "HTTP 403" >&2; exit 1; }
  for i in $FAKE_IDS; do echo "$i"; done; exit 0
fi
if [ "$1 $2" = "run download" ]; then
  id="$3"; dir=""
  while [ $# -gt 0 ]; do [ "$1" = "-D" ] && dir="$2"; shift; done
  case " $FAKE_HAVE " in *" $id "*) mkdir -p "$dir"; echo "{\"from\": $id}" > "$dir/record.json"; exit 0;; esac
  echo "no artifact" >&2; exit 1
fi
exit 2
'''


@pytest.fixture
def run_script(tmp_path):
    (tmp_path / "bin").mkdir()
    gh = tmp_path / "bin" / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)

    def run(ids, have, list_fails=False):
        out, log = tmp_path / "out", tmp_path / "gh.log"
        env = {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "FAKE_IDS": ids, "FAKE_HAVE": have,
               "FAKE_LOG": str(log), "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "300", "GH_TOKEN": "t"}
        if list_fails:
            env["FAKE_LIST_FAILS"] = "1"
        r = subprocess.run(["bash", str(SCRIPT), str(out)], env=env, capture_output=True, text=True, timeout=60)
        rec = out / "record.json"
        got = json.loads(rec.read_text())["from"] if rec.exists() else None
        return r.returncode, got, r.stdout, log.read_text() if log.exists() else ""
    return run


def test_newest_earlier_run_with_a_record_wins_and_current_run_is_skipped(run_script):
    rc, got, _, log = run_script("300 250 200", "250 200")
    assert (rc, got) == (0, 250)
    assert "run download 300" not in log
    assert "-n source-manifest-record" in log


def test_only_scheduled_runs_of_this_workflow_on_main_are_listed(run_script):
    _, _, _, log = run_script("300 250", "250")
    for w in ("--event schedule", "--branch main", "scheduled.yml", "--status completed"):
        assert w in log


def test_only_the_newest_earlier_run_is_tried(run_script):
    rc, got, out, log = run_script("300 250 200", "200")
    assert (rc, got, "::notice" in out, "run download 200" in log) == (0, None, True, False)


def test_no_record_anywhere_is_a_notice_not_a_failure(run_script):
    rc, got, out, _ = run_script("300 250", "")
    assert (rc, got, "::notice" in out) == (0, None, True)


def test_no_earlier_run_at_all(run_script):
    rc, got, out, _ = run_script("", "")
    assert (rc, got, "::notice" in out) == (0, None, True)


def test_a_failed_listing_is_a_notice_not_a_failure(run_script):
    rc, got, out, _ = run_script("250", "250", list_fails=True)
    assert (rc, got, "::notice" in out) == (0, None, True)
