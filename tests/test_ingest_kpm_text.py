"""oregon-kpm#94: the ingester deleted source text from the mirrored `## Full text`.

The old filter dropped EVERY line that was only 1-3 digits (19,727 lines in 767 documents:
table values, footnote markers, subscripts) and every top/bottom line repeated on more than
half the pages (6,938 lines in 578 documents -- nearly all of it the report's own section
labels, `Data Collection Period`, `Factors Affecting Results`, the chart legend).

The corpus rule is that the full text is the source's text, complete and verbatim. These
tests pin the seam `ingest_kpm.clean_pages(pages)`: given each page's lines as pypdf emitted
them, return the lines that are kept. Only furniture may go.

The fixtures in tests/fixtures/real_pages.json are pypdf's own page text for four real PDFs
(hash-verified against `_meta/source-manifest.yml`; each entry records the source file and
which pages were cut), not hand-typed approximations.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import ingest_kpm as ik  # noqa: E402

FIX = json.loads((Path(__file__).parent / "fixtures" / "real_pages.json").read_text("utf-8"))


def pages(rid):
    return FIX[rid]["pages"]


def nonblank(pgs):
    return [l.strip() for p in pgs for l in p if l.strip()]


def removed(rid):
    """Lines (as a multiset difference) the cleaner dropped from a fixture."""
    kept = list(ik.clean_pages(pages(rid)))
    gone = nonblank(pages(rid))
    for l in kept:
        gone.remove(l)
    return gone


class TestTableValuesSurvive:
    def test_the_ccb_report_loses_no_line_at_all(self):
        """A Construction Contractors Board report has no page numbers and no running header.
        Its table values (bare 1-3 digit lines) and its per-measure labels must all survive."""
        assert removed("appr-ccb-2025-09-29") == []

    def test_bare_numeric_table_values_are_kept(self):
        small = [l for l in nonblank(pages("appr-ccb-2025-09-29")) if l.isdigit() and len(l) <= 3]
        assert len(small) >= 20
        assert [l for l in ik.clean_pages(pages("appr-ccb-2025-09-29"))
                if l.isdigit() and len(l) <= 3] == small

    def test_a_footnote_or_subscript_digit_at_a_page_end_is_not_a_page_number(self):
        """ODOE 2024 pages end in `2`, `1`, `3`, `5`, `7`, `8`, `9`: footnote markers and table
        cells, with no counter running through them."""
        assert [l for l in removed("appr-odoe-2024-09-26") if l.isdigit()] == []


class TestSectionLabelsSurvive:
    def test_data_collection_period_is_not_stripped_as_a_running_header(self):
        kept = ik.clean_pages(pages("appr-ccb-2025-09-29"))
        assert sum(l.startswith("Data Collection Period") for l in kept) == 9

    def test_the_chart_legend_is_not_stripped_as_a_running_footer(self):
        kept = ik.clean_pages(pages("appr-ccb-2025-09-29"))
        assert kept.count("actual target") == 9


class TestRealFurnitureStillGoes:
    def test_a_page_counter_running_through_the_document_is_removed(self):
        """DLCD 2016 prints 6, 7, 8 ... as the last line of consecutive pages."""
        gone = removed("dlcdappr2016-final")
        assert gone == [str(n) for n in range(6, 19)]

    def test_the_browser_print_header_repeated_on_every_page_is_removed(self):
        """kpm-appr-2019-final: `9/26/2019 KPM - View Report` heads all 15 pages."""
        gone = removed("kpm-appr-2019-final")
        assert gone == ["9/26/2019 KPM - View Report"] * 15

    def test_a_counter_line_is_only_removed_where_it_continues_the_count(self):
        pgs = [[f"text {i}", str(i + 1)] for i in range(6)]
        pgs[3][1] = "41"          # a table value that does not continue the count
        kept = ik.clean_pages(pgs)
        assert "41" in kept and "3" not in kept and "6" not in kept

