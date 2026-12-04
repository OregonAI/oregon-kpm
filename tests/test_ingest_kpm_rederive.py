"""oregon-kpm#94: re-derive the mirrored text from the stored PDFs, offline.

`--rederive` exists so a fix to the text rules can reach the 869 committed reports WITHOUT
the fetch loop: it never touches the network, never rewrites the manifest, never deletes a
report, and changes nothing in a report except the `## Full text` body, `source_sha256` and
the anchor note in `conversion_notes` (the only fields that are a function of that body).

report_before_94.md is the real committed appr-ccb-2025-09-29 report as it stood before the
fix: its body is missing the KPM table values and every `Data Collection Period` line, and
its conversion_notes says that anchor is missing.
"""
from __future__ import annotations

import json
import re
import sys
import urllib.request
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import ingest_kpm as ik  # noqa: E402

FIXDIR = Path(__file__).parent / "fixtures"
BEFORE = (FIXDIR / "report_before_94.md").read_text("utf-8")
PAGES = json.loads((FIXDIR / "real_pages.json").read_text("utf-8"))["appr-ccb-2025-09-29"]["pages"]
NEW_TEXT = "\n".join(ik.clean_pages(PAGES))


def split(md):
    m = re.match(r"---\n(.*?)\n---\n(.*)\Z", md, flags=re.S)
    return yaml.safe_load(m.group(1)), m.group(2)


def fulltext(md):
    return md.split("\n## Full text\n\n", 1)[1]


class TestRederiveReport:
    def test_the_body_becomes_the_new_text_and_the_glance_section_is_untouched(self):
        out = ik.rederive_report(BEFORE, NEW_TEXT, "f" * 64, [])
        assert fulltext(out) == NEW_TEXT + "\n"
        assert split(out)[1].split("## Full text")[0] == split(BEFORE)[1].split("## Full text")[0]

    def test_only_the_hash_and_the_anchor_note_change_in_the_frontmatter(self):
        out = ik.rederive_report(BEFORE, NEW_TEXT, "f" * 64, [])
        a, b = split(BEFORE)[0], split(out)[0]
        changed = {k for k in a if a[k] != b[k]}
        assert changed == {"source_sha256", "conversion_notes"}
        assert b["source_sha256"] == "f" * 64
        assert b["retrieved"] == "2026-07-31"          # when the PDF was fetched, not today
        assert b["conversion_notes"] == ""             # the anchor is present again

    def test_an_anchor_still_missing_is_still_reported(self):
        out = ik.rederive_report(BEFORE, NEW_TEXT, "f" * 64, ["Report Year"])
        assert split(out)[0]["conversion_notes"] == "missing expected anchors: Report Year"

    def test_other_notes_survive_when_the_anchor_note_is_recomputed(self):
        md = BEFORE.replace(
            "conversion_notes: 'missing expected anchors: Data Collection Period'",
            "conversion_notes: 'OCR note; with a semicolon; missing expected anchors: "
            "Actual, Data Collection Period; filename implied reporting year 2020; the "
            "document states 2021 and the document wins'")
        out = ik.rederive_report(md, NEW_TEXT, "f" * 64, ["Actual"])
        assert split(out)[0]["conversion_notes"] == (
            "OCR note; with a semicolon; missing expected anchors: Actual; filename implied "
            "reporting year 2020; the document states 2021 and the document wins")

    def test_the_old_text_is_a_subsequence_of_the_new(self):
        """Pure restoration: every old line is still there, in order."""
        out = ik.rederive_report(BEFORE, NEW_TEXT, "f" * 64, [])
        new_lines = iter(fulltext(out).split("\n"))
        assert all(l in new_lines for l in fulltext(BEFORE).split("\n"))


class TestRederiveOne:
    @pytest.fixture
    def tree(self, tmp_path):
        snaps, reports = tmp_path / "snapshots", tmp_path / "reports"
        snaps.mkdir(), reports.mkdir()
        (reports / "doc.md").write_text(BEFORE, encoding="utf-8")
        return snaps, reports

    @pytest.fixture(autouse=True)
    def _no_network(self, monkeypatch):
        def boom(*a, **k):
            raise AssertionError("re-derive must never touch the network")
        monkeypatch.setattr(urllib.request, "urlopen", boom)
        monkeypatch.setattr(ik, "fetch_pdf", boom)

    def test_a_report_with_no_stored_pdf_is_left_exactly_as_it_was(self, tree):
        snaps, reports = tree
        status = ik.rederive_one("doc", snaps, reports, extract=lambda p: ("x", ""),
                                 hasher=lambda rid: "0" * 64)
        assert status == "no-pdf"
        assert (reports / "doc.md").read_text("utf-8") == BEFORE
        assert not (snaps / "doc.txt").exists()

    def test_a_stored_pdf_rewrites_the_snapshot_text_and_the_report(self, tree):
        snaps, reports = tree
        (snaps / "doc.pdf").write_bytes(b"%PDF-fake")
        seen = []
        status = ik.rederive_one("doc", snaps, reports, extract=lambda p: (seen.append(p) or NEW_TEXT, ""),
                                 hasher=lambda rid: "a" * 64)
        assert status == "rederived"
        assert seen == [snaps / "doc.pdf"]
        assert (snaps / "doc.txt").read_text("utf-8") == NEW_TEXT
        assert fulltext((reports / "doc.md").read_text("utf-8")) == NEW_TEXT + "\n"
        assert split((reports / "doc.md").read_text("utf-8"))[0]["source_sha256"] == "a" * 64

    def test_an_ocr_report_is_re_read_from_its_ocr_copy(self, tree):
        snaps, reports = tree
        md = BEFORE.replace("text_source: pdf-text", "text_source: ocr")
        (reports / "doc.md").write_text(md, encoding="utf-8")
        (snaps / "doc.pdf").write_bytes(b"%PDF-original")
        (snaps / "doc.ocr.pdf").write_bytes(b"%PDF-ocr")
        seen = []
        ik.rederive_one("doc", snaps, reports, extract=lambda p: (seen.append(p) or NEW_TEXT, ""),
                        hasher=lambda rid: "b" * 64)
        assert seen == [snaps / "doc.ocr.pdf"]


class TestRederiveRefusesToEmptyAReport:
    """S1 of the #94 review: `--rederive` on an OCR report whose `.ocr.pdf` is not in the PDF
    folder fell back to the original scan, extracted 0 characters from it, and wrote an empty
    Full text and an empty .txt. The ratio guard: over all 869 reports new/old length was
    never below 1.0 (4 identical, 865 grew, up to 1.36), so a re-derivation shorter than 90%
    of the committed text is a failed extraction, not a rule change."""

    RACING = (FIXDIR / "ocr_report_racing_2022.md").read_text("utf-8")

    @pytest.fixture
    def tree(self, tmp_path):
        snaps, reports, pdfs = tmp_path / "snapshots", tmp_path / "reports", tmp_path / "pdfs"
        for d in (snaps, reports, pdfs):
            d.mkdir()
        (reports / "appr-racing-2022.md").write_text(self.RACING, encoding="utf-8")
        return snaps, reports, pdfs

    @staticmethod
    def scan_without_text_layer(path):
        """A real PDF with no text layer, as the original racing scan is: the real extractor
        (pypdf) returns nothing for it."""
        from pypdf import PdfWriter
        w = PdfWriter()
        w.add_blank_page(width=612, height=792)
        with open(path, "wb") as fh:
            w.write(fh)

    def test_an_ocr_report_whose_ocr_copy_is_missing_is_left_as_committed(self, tree):
        snaps, reports, pdfs = tree
        self.scan_without_text_layer(pdfs / "appr-racing-2022.pdf")      # original only
        status = ik.rederive_one("appr-racing-2022", snaps, reports, pdf_dir=pdfs,
                                 hasher=lambda rid: "0" * 64)
        assert status == "no-pdf"
        assert (reports / "appr-racing-2022.md").read_text("utf-8") == self.RACING
        assert not (snaps / "appr-racing-2022.txt").exists()

    def test_an_empty_extraction_never_overwrites_a_report(self, tree):
        snaps, reports, pdfs = tree
        self.scan_without_text_layer(pdfs / "appr-racing-2022.ocr.pdf")  # present, but blank
        (snaps / "appr-racing-2022.txt").write_text("committed snapshot", encoding="utf-8")
        status = ik.rederive_one("appr-racing-2022", snaps, reports, pdf_dir=pdfs,
                                 hasher=lambda rid: "0" * 64)
        assert status == "refused"
        assert (reports / "appr-racing-2022.md").read_text("utf-8") == self.RACING
        assert (snaps / "appr-racing-2022.txt").read_text("utf-8") == "committed snapshot"

    @pytest.mark.parametrize("keep,status", [(0.5, "refused"), (0.89, "refused"),
                                             (0.91, "rederived"), (1.0, "rederived")])
    def test_a_text_much_shorter_than_the_committed_text_is_refused(self, tree, keep, status):
        snaps, reports, pdfs = tree
        (pdfs / "appr-racing-2022.ocr.pdf").write_bytes(b"%PDF-ocr")
        old = fulltext(self.RACING).strip()
        shorter = old[:int(len(old) * keep)]
        got = ik.rederive_one("appr-racing-2022", snaps, reports, pdf_dir=pdfs,
                              extract=lambda p: (shorter, ""), hasher=lambda rid: "0" * 64)
        assert got == status
        if status == "refused":
            assert (reports / "appr-racing-2022.md").read_text("utf-8") == self.RACING

    def test_rederive_all_lists_what_it_refused(self, tree):
        snaps, reports, pdfs = tree
        self.scan_without_text_layer(pdfs / "appr-racing-2022.ocr.pdf")
        result = ik.rederive_all(snaps, reports, pdf_dir=pdfs, hasher=lambda rid: "0" * 64)
        assert result == {"rederived": [], "no-pdf": [], "refused": ["appr-racing-2022"]}


class TestRederiveAll:
    def test_every_report_is_visited_and_none_is_deleted(self, tmp_path, monkeypatch):
        snaps, reports = tmp_path / "s", tmp_path / "r"
        snaps.mkdir(), reports.mkdir()
        for rid in ("a", "b", "c"):
            (reports / f"{rid}.md").write_text(BEFORE, encoding="utf-8")
        (snaps / "a.pdf").write_bytes(b"%PDF")
        (snaps / "b.pdf").write_bytes(b"%PDF")
        result = ik.rederive_all(snaps, reports, extract=lambda p: (NEW_TEXT, ""),
                                 hasher=lambda rid: "c" * 64)
        assert result == {"rederived": ["a", "b"], "no-pdf": ["c"], "refused": []}
        assert sorted(p.name for p in reports.glob("*.md")) == ["a.md", "b.md", "c.md"]
        assert (reports / "c.md").read_text("utf-8") == BEFORE

    def test_only_restricts_the_run_to_one_report(self, tmp_path):
        snaps, reports = tmp_path / "s", tmp_path / "r"
        snaps.mkdir(), reports.mkdir()
        for rid in ("a", "b"):
            (reports / f"{rid}.md").write_text(BEFORE, encoding="utf-8")
            (snaps / f"{rid}.pdf").write_bytes(b"%PDF")
        result = ik.rederive_all(snaps, reports, only="b", extract=lambda p: (NEW_TEXT, ""),
                                 hasher=lambda rid: "c" * 64)
        assert result == {"rederived": ["b"], "no-pdf": [], "refused": []}
        assert (reports / "a.md").read_text("utf-8") == BEFORE

    def test_pdfs_can_live_in_another_checkout_while_text_lands_in_snapshots(self, tmp_path):
        snaps, reports, pdfs = tmp_path / "s", tmp_path / "r", tmp_path / "elsewhere"
        for d in (snaps, reports, pdfs):
            d.mkdir()
        (reports / "a.md").write_text(BEFORE, encoding="utf-8")
        (pdfs / "a.pdf").write_bytes(b"%PDF")
        seen = []
        result = ik.rederive_all(snaps, reports, pdf_dir=pdfs,
                                 extract=lambda p: (seen.append(p) or NEW_TEXT, ""),
                                 hasher=lambda rid: "d" * 64)
        assert result["rederived"] == ["a"] and seen == [pdfs / "a.pdf"]
        assert (snaps / "a.txt").read_text("utf-8") == NEW_TEXT

    def test_the_default_hash_is_the_toolkits_own_even_when_the_pdf_is_elsewhere(self, tmp_path):
        repo = pytest.importorskip("corpus_toolkit.repo")   # not installed in the unit-tests job
        snaps, reports, pdfs = tmp_path / "s", tmp_path / "r", tmp_path / "elsewhere"
        for d in (snaps, reports, pdfs):
            d.mkdir()
        (reports / "a.md").write_text(BEFORE, encoding="utf-8")
        (pdfs / "a.pdf").write_bytes(b"%PDF")
        ik.rederive_all(snaps, reports, pdf_dir=pdfs, extract=lambda p: (NEW_TEXT, ""))
        (pdfs / "a.txt").write_text(NEW_TEXT, encoding="utf-8")
        assert split((reports / "a.md").read_text("utf-8"))[0]["source_sha256"] == \
            repo.hash_snapshot("a", "pdf", pdfs)


class TestRederiveNeverTouchesTheManifest:
    """Review mutant M11: `--rederive` writing the manifest survived. The manifest holds the
    fetch-time content hashes the drift detector compares against; a re-reading of stored
    PDFs must leave it byte-identical."""

    MANIFEST_BYTES = b"sources:\n- filename: a.pdf\n  url: https://example.invalid/a.pdf\n  sha256: abc\n"

    def test_rederive_all_leaves_the_manifest_byte_identical(self, tmp_path, monkeypatch):
        snaps, reports = tmp_path / "s", tmp_path / "r"
        snaps.mkdir(), reports.mkdir()
        manifest = tmp_path / "source-manifest.yml"
        manifest.write_bytes(self.MANIFEST_BYTES)
        monkeypatch.setattr(ik, "MANIFEST", manifest)
        monkeypatch.setattr(ik, "_write_manifest",
                            lambda *a, **k: (_ for _ in ()).throw(AssertionError("manifest write")))
        (reports / "a.md").write_text(BEFORE, encoding="utf-8")
        (snaps / "a.pdf").write_bytes(b"%PDF")
        ik.rederive_all(snaps, reports, extract=lambda p: (NEW_TEXT, ""),
                        hasher=lambda rid: "e" * 64)
        assert manifest.read_bytes() == self.MANIFEST_BYTES

    def test_the_command_line_entry_point_leaves_the_manifest_byte_identical(
            self, tmp_path, monkeypatch):
        pytest.importorskip("corpus_toolkit.repo")   # main() imports the toolkit; unit job lacks it
        snaps, reports = tmp_path / "s", tmp_path / "r"
        snaps.mkdir(), reports.mkdir()
        manifest = tmp_path / "source-manifest.yml"
        manifest.write_bytes(self.MANIFEST_BYTES)
        monkeypatch.setattr(ik, "MANIFEST", manifest)
        monkeypatch.setattr(ik, "SNAPSHOTS", snaps)
        monkeypatch.setattr(ik, "OUT_DIR", reports)
        monkeypatch.setattr(ik, "extract_text", lambda p: (NEW_TEXT, ""))
        (reports / "a.md").write_text(BEFORE, encoding="utf-8")
        (snaps / "a.pdf").write_bytes(b"%PDF")
        monkeypatch.setattr(sys, "argv", ["ingest_kpm.py", "--rederive"])
        assert ik.main() == 0
        assert manifest.read_bytes() == self.MANIFEST_BYTES
        assert (snaps / "a.txt").read_text("utf-8") == NEW_TEXT


class TestOneImplementationOfTheAnchorNote:
    """Review ST1/ST2: a fresh ingest and `--rederive` must write the same anchor note, in the
    same place among the other notes."""

    SRC = {"_id": "doc", "filename": "doc.pdf", "url": "https://example.invalid/doc.pdf"}

    def build(self, missing):
        return ik.build_document(self.SRC, NEW_TEXT, "a" * 64, "2026", "Some Agency",
                                 "socrata", missing, "2025", "pdf-text", None)

    def test_missing_anchors_agrees_with_the_anchor_list(self):
        assert ik.missing_anchors(NEW_TEXT) == []
        assert ik.missing_anchors("Report Year 2020 Actual Target") == \
            ["KPM #", "Data Collection Period"]
        assert ik.missing_anchors("KPM#Report Year ActualTargetDataCollectionPeriod") == []

    def test_a_rederived_anchor_clause_lands_where_a_fresh_ingest_puts_it(self):
        fresh = split(self.build(["Actual", "Target"]))[0]["conversion_notes"]
        assert "missing expected anchors: Actual, Target; filename implied" in fresh
        without = self.build([])
        again = ik.rederive_report(without, NEW_TEXT, "a" * 64, ["Actual", "Target"])
        assert split(again)[0]["conversion_notes"] == fresh
