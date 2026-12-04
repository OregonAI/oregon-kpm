"""oregon-kpm#94 review S2: the six OCR reports' conversion_notes quote a figure count and
agreement rates that were measured on the text as ingested BEFORE the #94 restoration.
Paddle is not run here, so the notes are not re-scored; they say what was measured on what.

ocr_report_racing_2022.md is the real committed appr-racing-2022 report as of the #94 data
commit: its note says 250 figures, its text holds 265.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import ingest_kpm as ik  # noqa: E402
import ocr_corroborate as oc  # noqa: E402

RACING = (Path(__file__).parent / "fixtures" / "ocr_report_racing_2022.md").read_text("utf-8")
HEAD, TEXT = RACING.split("\n## Full text\n\n", 1)
NOTE = yaml.safe_load(HEAD.split("---\n", 2)[1])["conversion_notes"]
MARK = "oregon-kpm#94"


def test_the_fixture_is_the_pre_restoration_note_over_the_restored_text():
    assert "82% of the 250 figures" in NOTE and MARK not in NOTE
    assert oc.figure_count(TEXT) == 265


class TestRestorationNotes:
    def test_the_note_says_when_the_rates_were_measured_and_what_is_unchecked(self):
        out = oc.restoration_notes(NOTE, TEXT)
        assert "98% of the word sequence and 82% of the 250 figures" in out   # not rewritten
        assert MARK in out and "held 250 figures" in out
        assert "now holds 265 figures" in out
        assert "15 restored" in out and "NOT checked by a second engine" in out

    def test_the_original_wording_around_it_is_preserved(self):
        out = oc.restoration_notes(NOTE, TEXT)
        assert out.startswith(NOTE.split("; NOT human-verified")[0])
        assert out.endswith("NOT human-verified — treat every number as unchecked against "
                            "the source")

    def test_applying_it_twice_changes_nothing(self):
        once = oc.restoration_notes(NOTE, TEXT)
        assert oc.restoration_notes(once, TEXT) == once

    def test_the_count_follows_the_text_when_it_is_re_derived_again(self):
        once = oc.restoration_notes(NOTE, TEXT)
        out = oc.restoration_notes(once, TEXT + "\n99.5%\n12")
        assert "held 250 figures" in out and "now holds 267 figures" in out
        assert "17 restored" in out and out.count(MARK) == 1

    def test_a_note_not_written_by_the_generator_still_gets_an_honest_clause(self):
        out = oc.restoration_notes("some other OCR note", TEXT)
        assert out.startswith("some other OCR note") and "now holds 265 figures" in out
        assert "NOT checked by a second engine" in out and " held " not in out


class TestRederiveReportOnAnOcrReport:
    def test_the_ocr_note_is_amended_and_the_anchor_clause_still_follows_it(self):
        out = ik.rederive_report(RACING, TEXT, "f" * 64, ["Actual"])
        notes = yaml.safe_load(out.split("---\n", 2)[1])["conversion_notes"]
        assert "now holds 265 figures" in notes
        assert notes.endswith("; missing expected anchors: Actual")
        assert notes.count(MARK) == 1

    def test_a_report_that_is_not_ocr_keeps_its_notes(self):
        md = RACING.replace("text_source: ocr", "text_source: pdf-text")
        out = ik.rederive_report(md, TEXT, "f" * 64, [])
        notes = yaml.safe_load(out.split("---\n", 2)[1])["conversion_notes"]
        assert MARK not in notes
