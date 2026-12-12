"""oregon-kpm#87: a request that is inconclusive two weekly runs in a row fails the job.

`--check` warns (exit 0) when upstream could not be fully fetched (owner decision 2026-11-18).
Left there, the same request failing every week stays green forever. The check now writes a small
JSON record of the requests that failed this run; the next run is handed it with
`--previous-record`, and a request in both records fails, naming both dates.

Tested at two seams: the pure decision (`evaluate_escalation`) and `main()`, with `build` faked
(the network is the true external edge) so the flags, the annotations and the exit code are real.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import enumerate_kpm as ek  # noqa: E402

A = "verify https://www.oregonlegislature.gov/lfo/APPR/a.pdf"
B = "search 'KPM' start=1"
D1, D2 = "2026-12-07", "2026-12-14"


def _prev(requests, date=D1):
    return {"version": 1, "date": date,
            "requests": {k: {"reason": r} for k, r in requests.items()}}


def test_a_failure_line_splits_into_the_request_and_the_reason():
    assert ek.split_failure("verify https://h.example/a.pdf: HTTP 503") == (
        "verify https://h.example/a.pdf", "HTTP 503")
    assert ek.split_failure("search 'KPM: 2024' start=11: URLError: timed out") == (
        "search 'KPM: 2024' start=11", "URLError: timed out")
    assert ek.split_failure("range-probe https://h.example/a.pdf: TimeoutError: x")[0] == \
        "range-probe https://h.example/a.pdf"
    assert ek.split_failure("something unforeseen") == ("something unforeseen", "")


def test_first_run_records_the_failed_requests_and_fails_nothing():
    failures, notes, rec = ek.evaluate_escalation(
        None, [f"{A}: HTTP 503", f"{B}: URLError: timed out"], D1)
    assert failures == []
    assert (rec["date"], sorted(rec["requests"])) == (D1, sorted([A, B]))
    assert rec["requests"][A]["reason"] == "HTTP 503"


def test_once_inconclusive_only_warns():
    failures, _, rec = ek.evaluate_escalation(_prev({}), [f"{A}: HTTP 503"], D2)
    assert failures == []
    assert list(rec["requests"]) == [A]


def test_twice_in_a_row_fails_and_names_the_request_and_both_dates():
    failures, _, rec = ek.evaluate_escalation(
        _prev({A: "HTTP 503"}), [f"{A}: HTTP 503", f"{B}: HTTP 500"], D2)
    assert len(failures) == 1
    assert all(s in failures[0] for s in (A, D1, D2))
    assert sorted(rec["requests"]) == sorted([A, B])  # still recorded for next week


def test_two_requests_twice_each_get_their_own_failure():
    failures, _, _ = ek.evaluate_escalation(
        _prev({A: "x", B: "y"}), [f"{A}: x", f"{B}: y"], D2)
    assert len(failures) == 2


def test_no_threshold_on_the_number_of_failed_requests():
    many = {f"verify https://h.example/{i}.pdf": "HTTP 503" for i in range(500)}
    failures, _, _ = ek.evaluate_escalation(_prev(many), [f"{k}: HTTP 503" for k in many], D2)
    assert len(failures) == 500


def test_a_recovered_request_is_dropped_and_does_not_fail():
    failures, _, rec = ek.evaluate_escalation(_prev({A: "HTTP 503"}), [], D2)
    assert failures == [] and rec["requests"] == {}


def test_a_request_no_longer_made_is_dropped_and_does_not_fail():
    failures, _, rec = ek.evaluate_escalation(_prev({A: "HTTP 503"}), [f"{B}: HTTP 503"], D2)
    assert failures == []
    assert list(rec["requests"]) == [B]


@pytest.mark.parametrize("bad", [["x"], "oops", {"date": D1}, {"date": D1, "requests": [A]},
                                 {"requests": {A: {}}}, {"date": 5, "requests": {}}])
def test_a_wrong_shaped_record_is_no_previous_run(bad):
    failures, notes, rec = ek.evaluate_escalation(bad, [f"{A}: HTTP 503"], D2)
    assert failures == []
    assert notes and "no previous run" in notes[0]
    assert list(rec["requests"]) == [A]


def test_one_malformed_entry_is_ignored_and_the_good_one_still_escalates():
    prev = {"version": 1, "date": D1, "requests": {A: "junk", B: {"reason": "r"}}}
    failures, _, _ = ek.evaluate_escalation(prev, [f"{A}: x", f"{B}: x"], D2)
    assert len(failures) == 1 and B in failures[0]


def test_different_reasons_still_escalate_and_both_are_named():
    failures, _, _ = ek.evaluate_escalation(
        _prev({A: "HTTP 503"}), [f"{A}: URLError: timed out"], D2)
    assert len(failures) == 1
    assert "HTTP 503" in failures[0] and "URLError: timed out" in failures[0]


def test_the_same_request_failing_twice_in_one_run_is_one_entry():
    _, _, rec = ek.evaluate_escalation(None, [f"{A}: HTTP 503", f"{A}: HTTP 502"], D1)
    assert list(rec["requests"]) == [A]


class TestRecordFile:
    def test_missing_is_none_with_a_notice(self, tmp_path):
        got, note = ek.load_record(tmp_path / "nope.json")
        assert got is None and "no previous record" in note

    def test_unreadable_is_none_with_a_notice(self, tmp_path):
        p = tmp_path / "r.json"
        p.write_text("{not json", encoding="utf-8")
        got, note = ek.load_record(p)
        assert got is None and "unreadable" in note

    def test_round_trip(self, tmp_path):
        _, _, rec = ek.evaluate_escalation(None, [f"{A}: HTTP 503"], D1)
        p = tmp_path / "sub" / "r.json"
        ek.write_record(p, rec)
        assert ek.load_record(p) == (rec, "")

    def test_no_path_is_no_previous_run(self):
        assert ek.load_record(None)[0] is None


class TestMain:
    """The flag wiring, through main() with the fetch faked."""

    @pytest.fixture
    def run(self, monkeypatch, tmp_path, capsys):
        manifest = tmp_path / "source-manifest.yml"
        manifest.write_text("same\n")
        monkeypatch.setattr(ek, "MANIFEST", manifest)
        monkeypatch.setattr(ek.yaml, "safe_dump", lambda *a, **k: "same\n")
        monkeypatch.setattr(ek, "today", lambda: __import__("datetime").date(2026, 12, 14))

        def go(failed, *flags):
            ek.FAILED.clear()
            ek.FAILED.extend(failed)
            monkeypatch.setattr(ek, "build", lambda skip_sweep=False: {"sources": []})
            monkeypatch.setattr(sys, "argv", ["enumerate_kpm.py", "--check", *flags])
            code = ek.main()
            return code, capsys.readouterr().out
        yield go
        ek.FAILED.clear()

    def test_without_the_flags_behaviour_is_unchanged(self, run):
        code, out = run([f"{A}: HTTP 503"])
        assert code == 0 and "::warning title=source-manifest inconclusive" in out
        assert "::error" not in out

    def test_first_run_notices_the_missing_record_warns_and_writes_the_record(self, run, tmp_path):
        prev, outp = tmp_path / "prev.json", tmp_path / "out.json"
        code, out = run([f"{A}: HTTP 503"], "--previous-record", str(prev), "--record-out", str(outp))
        assert code == 0
        assert "::notice title=source-manifest escalation::" in out
        assert "::warning title=source-manifest inconclusive" in out
        assert list(json.loads(outp.read_text())["requests"]) == [A]

    def test_second_run_fails_with_an_error_naming_both_dates(self, run, tmp_path):
        prev = tmp_path / "prev.json"
        prev.write_text(json.dumps(_prev({A: "HTTP 503"})))
        code, out = run([f"{A}: HTTP 503"], "--previous-record", str(prev))
        assert code == 1
        errs = [l for l in out.splitlines() if l.startswith("::error title=source-manifest inconclusive twice::")]
        assert len(errs) == 1 and all(s in errs[0] for s in (A, D1, "2026-12-14"))

    def test_a_clean_run_writes_an_empty_record_so_recovery_is_remembered(self, run, tmp_path):
        outp = tmp_path / "out.json"
        code, _ = run([], "--record-out", str(outp))
        assert code == 0 and json.loads(outp.read_text())["requests"] == {}

    def test_a_corrupt_record_never_fails_the_job(self, run, tmp_path):
        prev = tmp_path / "prev.json"
        prev.write_text("[]")
        code, out = run([f"{A}: HTTP 503"], "--previous-record", str(prev))
        assert code == 0 and "::error" not in out and "::notice" in out

    def test_the_record_flags_without_check_are_refused(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sys, "argv", ["enumerate_kpm.py", "--record-out", str(tmp_path / "o.json")])
        with pytest.raises(SystemExit) as e:
            ek.main()
        assert e.value.code == 2


def test_a_request_failing_twice_in_one_run_keeps_the_first_reason():
    _, _, rec = ek.evaluate_escalation(None, [f"{A}: HTTP 503", f"{A}: HTTP 500"], D1)
    assert rec["requests"][A]["reason"] == "HTTP 503"
