#!/usr/bin/env python3
"""Ingest Annual Performance Progress Reports from _meta/source-manifest.yml.

  python3 src/ingest_kpm.py --years 2016,2017,2018     # the validated first slice
  python3 src/ingest_kpm.py --only appr-boa-2016-10-07
  python3 src/ingest_kpm.py --limit 5 --refetch
  python3 src/ingest_kpm.py --rederive [--only DOC_ID] [--pdf-dir DIR]   # offline, no fetch

THE DOCUMENT IS THE AUTHORITY ON ITS OWN REPORTING YEAR, NOT ITS FILENAME.

Every APPR states `Reporting Year <YYYY>` on page 1, and this ingester reads it there.
That is not belt-and-braces; the filenames genuinely cannot be trusted:

  * `OBD Annual Performance Progress Report.pdf` carries no year at all. It is Reporting
    Year 2019.
  * `Updated 2016 APPR_CFB_2017-16-02.pdf` names two different years.
  * The same agency published `OBD 2018 Annual Performance Progress Report.pdf` WITH a
    year and the file above WITHOUT one, in the same convention.

So `reporting_year` comes from the text, `year_source: document` records that it did, and
any disagreement with the manifest's filename-derived guess is reported rather than
silently resolved. A disagreement is a finding about the upstream naming, not noise.

THE FILENAME IS NOT THE AGENCY EITHER. `OBD` is the Board of DENTISTRY. `OBDD` is the
Business Development Department. Two agencies, near-identical codes, and the only reliable
statement of which is which is the agency name printed on page 1. Socrata's clean agency
name is used to cross-check where it has one.

EXTRACTION IS NOT UNIFORM WITHIN A SINGLE REPORT. Measured on the Board of Dentistry's
2019 report, the same data appears in two layouts on adjacent pages:

    page 3:  Report Year 2015 2016 2017 2018 2019
             Actual 100% 100% 100% 100% 100%      <- values inline after the label

    page 4:  Report Year                          <- values one per line
             2015
             2016
             Actual
             12
             11

A series parser written against either layout silently returns nothing on the other. Stage
3 must handle both and reconcile series length against the year run; this stage only
records the text and asserts the anchors are present, so a Stage 3 failure cannot be
mistaken for a fetch problem.

PDF text extraction also inserts spurious intra-word spaces ("Annual P erform ance P
rogress R eport"), so anchor matching normalises whitespace before comparing and falls
back to a space-stripped comparison.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# `pypdf` and `corpus_toolkit.repo` are deliberately NOT imported at module level. The
# `unit-tests` CI job installs only pyyaml + pytest (its own comment says so) precisely so
# it can test this module's crosswalk seam (registry_stamp() et al.) without the heavier
# fetch/hash dependencies those functions never touch. Import them lazily, at the top of
# each function that actually calls into pypdf or corpus_toolkit, so `import ingest_kpm`
# stays importable there. oregon-kpm#44 review.

MANIFEST = ROOT / "_meta" / "source-manifest.yml"
SNAPSHOTS = ROOT / "_meta" / "snapshots"
OUT_DIR = ROOT / "reports"
# Rendered page images for the second OCR engine. Gitignored and disposable -- they are an
# input to the corroboration check, never evidence, and they rebuild from the PDF on demand.
CACHE = ROOT / "_meta" / ".cache"

from ocr_corroborate import (MIN_AGREEMENT, MIN_DICT_RATIO,      # noqa: E402
                             MIN_WORDS)

UA = "OregonAI-corpus-platform/1.0 (+https://github.com/OregonAI/oregon-kpm)"

# Anchors the seed verified present in 5 of 5 sampled reports, re-verified here. Their
# ABSENCE is what distinguishes a scanned image from a text PDF, so it is checked at
# ingestion rather than discovered by Stage 3 as a mysterious empty series.
ANCHORS = ["KPM #", "Report Year", "Actual", "Target", "Data Collection Period"]

# PAGE-1 FURNITURE THAT IS NOT AN AGENCY NAME. find_agency takes the first substantial line
# on page 1, and for three documents that line was the BROWSER'S PRINT HEADER, so the corpus
# shipped 195 rows attributed to agencies called `9/25/23, 5:36 PM`, `9/26/2019 KPM - View
# Report`, and `Agency Management Report`.
#
# These reports are printed to PDF from kpm.dasapp.oregon.gov, and the print header carries a
# timestamp, the source URL, and the application's own page title above the real cover line.
# The agency was there all along -- `Department of Veterans' Affairs` is the FOURTH line of
# appr-odva-2023-9-26 -- so this skips the furniture rather than reaching for a fallback.
#
# Matched anywhere in the line, not anchored: OCR of a print header interleaves the timestamp
# and the page number on one line.
PAGE_FURNITURE = re.compile(
    r"https?://"                              # the source URL the browser stamps
    r"|\d{1,2}/\d{1,2}/\d{2,4}"               # a printed date, with or without a time
    r"|KPM\s*-\s*View\s*Report"               # the web application's page title
    r"|Agency\s+Management\s+Report"          # the report generator's own banner
    r"|KPMs?\s+for\s+Reporting\s+Year"        # ditto, the subtitle
    r"|^\s*Published\s*:", re.I)

REPORTING_YEAR = re.compile(r"Reporting\s+Year\s*[:\-]?\s*((?:19|20)\d{2})", re.I)
REPORTING_YEAR_TIGHT = re.compile(r"ReportingYear[:\-]?((?:19|20)\d{2})", re.I)


def slug(text: str) -> str:
    """Filename -> a legal document id.

    The schema requires ^[a-z0-9][a-z0-9-]+$ and the file stem must equal the id, but
    upstream names carry spaces, capitals, parentheses and at least one typo
    ("ODAg KPM Reprot.pdf"). The mapping is recorded in `source_filename` so the id can
    always be traced back to the file it came from.
    """
    s = re.sub(r"\.pdf$", "", text, flags=re.I).lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return re.sub(r"-{2,}", "-", s) or "untitled"


def _write_manifest(manifest_data: dict) -> None:
    """Serialize the (possibly-updated) manifest back to disk.

    `_id` is an in-memory convenience main() stamps onto every source dict (see slug())
    and must never reach the committed file -- it is not part of the schema and
    src/enumerate_kpm.py does not write it either. Stripped here, not at the mutation
    site, so callers never have to remember to do it themselves.

    Same yaml.safe_dump() options as src/enumerate_kpm.py uses, so a source untouched by
    this run round-trips byte-for-byte rather than picking up incidental reformatting
    that would show up as noise in a diff meant to carry exactly one field's change.
    """
    clean = dict(manifest_data)
    clean["sources"] = [{k: v for k, v in s.items() if k != "_id"}
                        for s in manifest_data["sources"]]
    MANIFEST.write_text(
        yaml.safe_dump(clean, sort_keys=False, allow_unicode=True, width=100))


def fetch_pdf(url: str, dest: Path, refetch: bool) -> None:
    if dest.is_file() and not refetch:
        return
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=180) as r:
        body = r.read()
    if not body.startswith(b"%PDF"):
        # Stage 1 verified with HEAD, which proves the headers say PDF and not that the
        # body is one. This is where that check lands, exactly as documented there.
        raise ValueError(f"not a PDF despite its content-type ({len(body)} bytes)")
    dest.write_bytes(body)


def page_furniture(pages: list[list[str]]) -> tuple[set[str], set[str]]:
    """Candidate running headers/footers: lines repeated at the top/bottom of most pages.

    Same threshold as oregon-audits and oregon-records-retention -- a line is a candidate
    only if it appears on more than half the pages. A candidate is NOT yet furniture:
    `clean_pages` removes it only if it also looks like browser/report chrome (see below).
    """
    if len(pages) < 4:
        return set(), set()
    top, bot = {}, {}
    for p in pages:
        for l in [x.strip() for x in p[:3] if x.strip()]:
            top[l] = top.get(l, 0) + 1
        for l in [x.strip() for x in p[-3:] if x.strip()]:
            bot[l] = bot.get(l, 0) + 1
    half = len(pages) / 2
    return ({l for l, n in top.items() if n > half},
            {l for l, n in bot.items() if n > half})


# oregon-kpm#94. A line is not a page number because it is 1-3 digits: in these reports
# that shape is overwhelmingly a TABLE VALUE (`84`, `81`, `83`), a footnote marker or a
# subscript. Measured on all 869 PDFs, the old rules (this one plus the repetition rule) removed
# 29,790 lines in 866 documents; the counter rule below removes 25 page numbers, in one
# document. The reports are browser prints; only a handful carry a counter at all.
_COUNTER = re.compile(r"(?:page\s+)?(\d{1,3})(?:\s*(?:of|/)\s*\d{1,3})?", re.I)


def page_counter_lines(pages: list[list[str]]) -> set[tuple[int, int]]:
    """(page index, line index) of every line that is a PAGE COUNTER, by evidence.

    A page number is the first or the last non-blank line of a page, in counter shape, whose
    value is the page's own position plus ONE offset shared by more than half the document's
    pages (and at least three). The offset is whatever the document uses -- a cover page
    that is not numbered shifts it -- and is learned from the document, never assumed.
    Anything that does not continue that count, wherever it sits, is source text.

    KNOWN LIMIT (oregon-kpm#94 review N3; pinned by tests, not solved): position and the
    shared count are all the evidence there is, so a real value that is first or last on its
    page and continues the count is removed -- e.g. a page whose counter is missing and which
    ends in a table value equal to its page number, or a document with no counter whose pages
    each open with a bare number equal to the page position. A coverage condition ("on nearly
    every page") would not separate them from a counter and would fail open on documents with
    an unnumbered cover. Measured on all 873 stored PDFs neither occurs: the only removals are
    the 25 numbers in dlcdappr2016-final.
    """
    found: set[tuple[int, int]] = set()
    if len(pages) < 3:
        return found
    for edge in ("first", "last"):
        cand: list[tuple[int, int, int]] = []      # (page, line index, value)
        for pi, lines in enumerate(pages):
            idx = [i for i, l in enumerate(lines) if l.strip()]
            if not idx:
                continue
            li = idx[0] if edge == "first" else idx[-1]
            s = lines[li].strip()
            m = _COUNTER.fullmatch(s)
            if m and len(s) <= 16:
                cand.append((pi, li, int(m.group(1))))
        offsets: dict[int, int] = {}
        for pi, _, v in cand:
            offsets[v - (pi + 1)] = offsets.get(v - (pi + 1), 0) + 1
        if not offsets:
            continue
        off, n = max(offsets.items(), key=lambda kv: kv[1])
        if n >= 3 and n > len(pages) / 2:
            found |= {(pi, li) for pi, li, v in cand if v - (pi + 1) == off}
    return found


def clean_pages(pages: list[list[str]]) -> list[str]:
    """The lines of the full text: every non-blank line EXCEPT page furniture.

    Furniture is exactly two things, and nothing else is ever dropped (oregon-kpm#94):

      1. a page counter -- see `page_counter_lines`;
      2. a line repeated at the top or bottom of most pages that is also browser/report
         chrome (PAGE_FURNITURE: a print-header URL or date, `KPM - View Report`, ...).

    Repetition alone is NOT enough. Each KPM is one page and every page opens with
    `Data Collection Period:` and closes with the chart legend `actual target`, so the old
    repetition-only rule stripped the report's own section labels (`Data Collection Period`
    877 lines in 105 documents, `Factors Affecting Results` 579 in 83, `How Are We Doing`
    210 in 31, over all 869) and the notes then claimed the anchor was missing.
    """
    head, foot = page_furniture(pages)
    chrome = {l for l in head | foot if PAGE_FURNITURE.search(l)}
    counters = page_counter_lines(pages)
    out: list[str] = []
    for pi, lines in enumerate(pages):
        for li, l in enumerate(lines):
            s = l.strip()
            if not s or s in chrome or (pi, li) in counters:
                continue
            out.append(s)
    return out


def looks_letter_spaced(text: str) -> bool:
    """Did the extractor put a space between EVERY character?

        'A n n u a l  P e r f o r m a n c e  P r o g r e s s  R e p o r t'

    Four Long-Term Care Ombudsman reports come out of pypdf like this. They are not scans
    and not corrupt -- the text layer is complete and the anchors are all present under the
    space-stripped comparison, so ingestion accepted them. Stage 3 could not read one line:
    `Report Year` never matches, the year run never starts, and all four documents
    contributed zero rows to the series while looking perfectly healthy.

    Collapsing the spaces in the string is NOT a fix. Word boundaries use the same single
    space as letter boundaries, so 'L o n g T e r m' collapses to 'LongTerm' and
    '2 0 1 9 2 0 2 0' to '20192020' -- the years would have to be re-split by guessing.
    Re-extracting with a different engine recovers the real spacing instead of inventing it.
    """
    toks = text.split()
    if len(toks) < 50:
        return False
    return sum(1 for t in toks if len(t) == 1) / len(toks) > 0.6


def pdftotext_pages(pdf_path: Path) -> list[str] | None:
    """Poppler's extractor, used ONLY as a fallback. Returns None if it is unavailable.

    `-layout` IS REQUIRED, not a preference. Plain `pdftotext` emits this table in column
    order rather than reading order, interleaving the legend into the middle of it:

        actual / Report Year / target / 2021 / 2022 / 2023 / 2024 / 2025

    so the year run starts on `target`, finds no year, and the block parses to nothing --
    the same zero-row outcome as the letter-spacing it was called in to fix. `-layout`
    preserves x-positions, which puts the legend on its own line and the years inline after
    `Report Year`, the layout Stage 3 already reads.
    """
    try:
        r = subprocess.run(["pdftotext", "-layout", str(pdf_path), "-"],
                           capture_output=True, timeout=180)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    return r.stdout.decode("utf-8", "replace").split("\f")


CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def strip_control(text: str) -> str:
    """Remove control bytes the PDF text layer should never have contained.

    Two documents carry a literal NUL inside their extracted text -- appr-odot-2020 mid-word
    in "Technology Expectations:", appr-orc-2025-09-18 on a line of its own -- and it
    propagates into three committed files each: the .txt, the .layout.txt and the report
    body.

    IT IS NOT HARMLESS, AND THE HARM IS THAT NOTHING NOTICES. `file` reports
    appr-orc-2025-09-18.md as `data` rather than text, and grep treats both as binary and
    skips them silently. During this corpus's own development that produced two false
    readings: a count of documents carrying `agency_key` came back 783/785 when the answer
    was 785, because grep declined to look inside these two. A tool that silently excludes a
    document is worse than one that errors, and every Python-based check in this repo reads
    them fine, so CI would never have caught it.

    THIS IS NOT THE "DISCLOSE, DO NOT REPAIR" CASE. That rule protects the source's own
    words -- lost letter spacing in an OCR'd heading stays lost rather than being guessed
    back. A NUL is not a word. It is a transport artefact with no glyph, no width and no
    meaning, and removing it changes no character a reader would ever see. Tab, newline and
    carriage return are deliberately kept: those carry layout.
    """
    return CONTROL.sub("", text)


def write_layout(pdf_path: Path, rid: str) -> int:
    """Write `<rid>.layout.txt`: the same text, with COLUMN POSITIONS PRESERVED.

    Stage 3 needs this and cannot get it any other way. pypdf's default reading-order
    extraction emits NOTHING for a blank table cell, so a five-year row with two blanks
    yields three values and no indication of which years they belong to. 3,300 measure runs
    fail the length gate for exactly that reason -- roughly 30% of the potential series, and
    55-58% in RY2022 and RY2024.

    NO FILL HEURISTIC CAN RECOVER THEM. Measured over 60 documents: 406 runs are missing
    trailing years, but 195 are missing the first FOUR, 181 the first two, and 52 alternate
    (0,2,4) -- the signature of a biennially-run survey. Filling forward or backward would
    silently attach real numbers to the wrong years in a large minority of cases, which reads
    as data rather than as an error. With x-positions the assignment is deterministic:
    1,743 of 1,748 partial runs resolved, 99.7%.

    WHY THIS IS COMMITTED RATHER THAN DERIVED AT STAGE 3. `snapshot_policy: hash-only` keeps
    the PDFs out of the repository, so CI has no PDF to re-extract from -- `build_series.py
    --check` runs against a checkout. The positional text has to be an artifact, not a
    computation.

    It is NOT the document body. `<rid>.txt` stays the reading-order extraction, because that
    is what `## Full text` serves and what a reader and the FTS index want; this file is
    padded to preserve geometry and is a parsing input only.
    """
    from pypdf import PdfReader   # lazy: see the note beside the module's imports
    try:
        pages = [p.extract_text(extraction_mode="layout") or ""
                 for p in PdfReader(str(pdf_path)).pages]
    except Exception:                               # noqa: BLE001 — fall back, do not fail
        pages = []
    text = strip_control(re.sub(r"\n{3,}", "\n\n", "\n".join(pages)).strip())

    # POPPLER WHEN pypdf's LAYOUT MODE RETURNS NOTHING. It does so for 12 documents -- the
    # six OCR'd scans, the three letter-spaced Ombudsman reports, and three more -- and an
    # empty sidecar is not a neutral outcome: Stage 3 then has no geometry for exactly the
    # documents whose reading-order text is worst, which is where it is needed most.
    #
    # Same engine and same flag as the extract_text fallback, for the same reason: `-layout`
    # preserves x-positions, plain pdftotext emits the table in column order.
    if len(text) < 500:
        alt = pdftotext_pages(pdf_path)
        if alt:
            cand = re.sub(r"\n{3,}", "\n\n", "\n".join(alt)).strip()
            if len(cand) > len(text):
                text = cand
    (SNAPSHOTS / f"{rid}.layout.txt").write_text(text, encoding="utf-8")
    return len(text)


def ocr_pdf(src_pdf: Path, dest_pdf: Path, force_rotate: bool) -> bool:
    """Write an OCR'd COPY beside the original. Returns False if OCR is unavailable.

    THE ORIGINAL IS NEVER TOUCHED. `source_sha256` hashes `<id>.pdf`, the bytes LFO
    actually served; the OCR'd copy is a derived artifact at `<id>.ocr.pdf` and is
    gitignored by the same `_meta/snapshots/*.pdf` rule. Overwriting the original would
    change the hash of the thing we claim to have downloaded.

    force_rotate exists because of appr-oprd-2022-08-15, whose pages are scanned 180 over.
    At tesseract's default OSD confidence, page 1 was left upside down and OCR'd as
    `:Peusiiqnd` for `Published:` -- 13,000 characters of confident garbage that passed the
    length check. `--rotate-pages-threshold 0` applies the orientation call even when
    tesseract is unsure, which is right for a page we ALREADY know failed to yield a
    reporting year, and wrong as a default for pages that are correctly oriented.
    """
    cmd = ["ocrmypdf", "-l", "eng", "--optimize", "0", "--output-type", "pdf",
           "--rotate-pages", "--deskew"]
    if force_rotate:
        cmd += ["--rotate-pages-threshold", "0"]
    try:
        r = subprocess.run([*cmd, str(src_pdf), str(dest_pdf)],
                           capture_output=True, timeout=900)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and dest_pdf.is_file()


def extract_text(pdf_path: Path) -> tuple[str, str]:
    """Returns (cleaned full text, raw first-page text).

    The first page is returned separately and UNCLEANED because the agency name and
    reporting year live there, and page-furniture stripping can remove a cover line that
    happens to repeat.
    """
    from pypdf import PdfReader   # lazy: see the note beside the module's imports
    reader = PdfReader(str(pdf_path))
    raw_pages = [(p.extract_text() or "") for p in reader.pages]

    # Fall back to poppler when pypdf letter-spaces the whole document, and ONLY then --
    # pypdf stays the extractor of record for all 779, so this cannot quietly change the
    # text of documents that were already fine. Verified on the fallback's own output: if
    # poppler is missing or letter-spaces it too, keep pypdf's text and let Stage 3 report
    # the block as unparsed rather than substitute an untested extraction.
    if looks_letter_spaced("\n".join(raw_pages)):
        alt = pdftotext_pages(pdf_path)
        if alt and not looks_letter_spaced("\n".join(alt)):
            raw_pages = alt
    out = clean_pages([t.splitlines() for t in raw_pages])
    text = strip_control(re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip())

    # A LINE OF PDF TEXT THAT STARTS WITH '## ' TRUNCATES THE DOCUMENT.
    # corpus_toolkit.repo.FULLTEXT_RE reads the section as ^## Full text\s*$(.*?)(?=^## |\Z),
    # so the first '## ' at column zero ends it and the rest of the body is silently lost
    # while the section still looks complete. oregon-audits lost half of six reports to
    # exactly this. One leading space defeats the anchor, and normalize_ws() erases it
    # before any comparison, so the in-order check and source_sha256 are unaffected.
    text = re.sub(r"^(#{1,6}\s)", r" \1", text, flags=re.M)
    return text, (raw_pages[0] if raw_pages else "")


# `main()` refuses a fresh ingest under MIN_CHARS ("scanned or broken PDF"); `--rederive`
# applies the same floor, and refuses a text shorter than MIN_KEEP of what is committed.
# MIN_KEEP is 0.9, chosen from the data (oregon-kpm#94 review S1): across all 869 reports
# new/old length is never below 1.0, so nothing legitimate is near it, while the failures it
# exists for (an unreadable scan, a truncated extraction) land far below. The headroom is for
# a future rule that strips a counter from every page of a long document, which costs <1%.
MIN_CHARS = 500
MIN_KEEP = 0.9

# Openings of the conversion_notes entries that build_document writes AFTER the anchor
# clause, in order (see build_document).
NOTES_AFTER_ANCHORS = ("filename implied reporting year", "agency name taken from")

_ANCHOR_NOTE = re.compile(r"missing expected anchors: [^;]*")


def missing_anchors(text: str) -> list[str]:
    """The ANCHORS absent from `text`. The ONE implementation: a fresh ingest (`main`) and
    `--rederive` both call it, so they cannot disagree on a report's anchor note."""
    flat = loose(text)
    nospace = re.sub(r"\s+", "", text)
    return [a for a in ANCHORS
            if a not in flat and re.sub(r"\s+", "", a) not in nospace]


def rederive_report(md: str, text: str, sha: str, missing: list[str]) -> str:
    """Return `md` with its `## Full text` body replaced by `text` -- and nothing else changed
    except the two frontmatter fields that are a function of that body: `source_sha256` and
    the `missing expected anchors` clause of `conversion_notes` (recomputed from `missing`).

    Everything the fetch loop stamped at retrieval time (`retrieved`, the crosswalk fields,
    the year and agency) stays as committed: this is a re-reading of the PDF already
    fetched, not a new retrieval. The frontmatter is re-dumped with build_document's own
    yaml options; that round-trips byte-for-byte on every committed report.
    """
    m = re.match(r"---\n(.*?)\n---\n(.*)\Z", md, flags=re.S)
    if not m or "\n## Full text\n\n" not in m.group(2):
        raise ValueError("not a report this ingester wrote: no frontmatter or no Full text")
    fm = yaml.safe_load(m.group(1))
    fm["source_sha256"] = sha
    notes = fm.get("conversion_notes") or ""
    if fm.get("text_source") == "ocr":
        from ocr_corroborate import restoration_notes    # lazy, as in main()
        notes = restoration_notes(notes, text)
    clause = ("missing expected anchors: " + ", ".join(missing)) if missing else ""
    if _ANCHOR_NOTE.search(notes):
        notes = _ANCHOR_NOTE.sub(clause, notes, count=1)
        notes = "; ".join(x for x in notes.split("; ") if x.strip(" ;"))
        notes = re.sub(r";\s*;", ";", notes).strip(" ;")
    elif clause:
        for later in NOTES_AFTER_ANCHORS:
            if later in notes:
                i = notes.index(later)
                notes = notes[:i] + clause + "; " + notes[i:]
                break
        else:
            notes = (notes + "; " if notes else "") + clause
    fm["conversion_notes"] = notes
    head = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True, width=100).rstrip()
    glance = m.group(2).split("\n## Full text\n\n", 1)[0]
    return f"---\n{head}\n---\n{glance}\n## Full text\n\n{text}\n"


def rederive_one(rid, snapshots, out_dir, extract=None, hasher=None, pdf_dir=None) -> str:
    """Re-read one stored PDF and rewrite its snapshot text and report. OFFLINE, always:
    there is no fetch here, no manifest write, and no delete. A report whose PDF is not
    stored (for an OCR report: whose `.ocr.pdf` is not stored) is left exactly as committed
    and reported as "no-pdf", never removed. A re-reading that comes out empty, under
    MIN_CHARS, or under MIN_KEEP of the committed text is "refused" and writes nothing: the
    rules only ever restored text (all 869 reports: new/old length 1.0 to 1.36), so a loss
    of more than a tenth is a failed extraction.

    The PDFs are gitignored (`snapshot_policy: hash-only`), so they live wherever a checkout
    that fetched them keeps them: `pdf_dir` says where, defaulting to `snapshots`. The text
    snapshot is always written to `snapshots`.
    """
    extract = extract or extract_text
    md_path = Path(out_dir) / f"{rid}.md"
    md = md_path.read_text(encoding="utf-8")
    pdf_dir = Path(pdf_dir or snapshots)
    pdf = pdf_dir / f"{rid}.pdf"
    if re.search(r"^text_source: ocr$", md, flags=re.M):
        # An OCR report's text came from the OCR copy. The original is the scan with no text
        # layer: re-reading THAT would extract nothing and write an empty report over a full
        # one. No OCR copy here means nothing to re-derive from, same as no PDF at all.
        pdf = pdf_dir / f"{rid}.ocr.pdf"
    if not pdf.is_file():
        return "no-pdf"
    text, _first_page = extract(pdf)
    committed = md.split("\n## Full text\n\n", 1)[-1].strip()
    if len(text) < MIN_CHARS or len(text) < MIN_KEEP * len(committed):
        return "refused"
    (Path(snapshots) / f"{rid}.txt").write_text(text, encoding="utf-8")
    if hasher is None:
        from corpus_toolkit.repo import hash_snapshot   # lazy, as in main()
        def hasher(r):
            # hash_snapshot wants the source file and the .txt side by side; the PDF may be
            # in another checkout (pdf_dir), so present both through a scratch directory
            # rather than re-implementing the toolkit's hashing contract here.
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                (Path(td) / f"{r}.pdf").symlink_to(pdf.resolve())
                (Path(td) / f"{r}.txt").symlink_to((Path(snapshots) / f"{r}.txt").resolve())
                return hash_snapshot(r, "pdf", Path(td))
    md_path.write_text(rederive_report(md, text, hasher(rid), missing_anchors(text)),
                       encoding="utf-8")
    return "rederived"


def rederive_all(snapshots, out_dir, only=None, extract=None, hasher=None,
                 pdf_dir=None) -> dict:
    """rederive_one over every committed report (or just `only`), in id order."""
    result: dict[str, list[str]] = {"rederived": [], "no-pdf": [], "refused": []}
    for md in sorted(Path(out_dir).glob("*.md")):
        if only and md.stem != only:
            continue
        result[rederive_one(md.stem, snapshots, out_dir, extract, hasher, pdf_dir)].append(md.stem)
    return result


def loose(s: str) -> str:
    return re.sub(r"\s+", " ", s)


def find_reporting_year(first_page: str, full_text: str) -> str | None:
    """The field of record. Page 1 first; fall back to the body, then to space-stripping."""
    for hay in (first_page, full_text[:4000]):
        m = REPORTING_YEAR.search(loose(hay))
        if m:
            return m.group(1)
    for hay in (first_page, full_text[:4000]):
        m = REPORTING_YEAR_TIGHT.search(re.sub(r"\s+", "", hay))
        if m:
            return m.group(1)
    return None


def find_agency(first_page: str, socrata_name: str | None) -> tuple[str, str]:
    """(agency name, where it came from). Socrata's name is clean; page 1 is authoritative.

    Returns the page-1 line when there is one, because the filename code cannot be trusted
    (OBD is Dentistry, OBDD is Business Development) and Socrata only covers 2016-2018.
    """
    for raw in first_page.splitlines():
        line = loose(raw).strip()
        if not line or REPORTING_YEAR.search(line):
            continue
        if re.search(r"annual\s*p?\s*erform", line, re.I):   # the title line, spacing-tolerant
            continue
        if PAGE_FURNITURE.search(line):
            continue
        if len(line) > 3:
            return line, "document"
    if socrata_name:
        return socrata_name, "socrata"
    return "", "unknown"


def agency_key(name: str) -> str:
    """A stable identity for one agency across the many ways its cover page names it.

    THE STATED NAME IS NOT AN IDENTIFIER, and treating it as one broke the series chain.
    `build_graph.py` links each agency's report to the year before it by matching on the
    agency string, so the Board of Accountancy filing as `Board of Accountancy` one year and
    `Accountancy, Board of` the next got NO edge between those years -- silently, because a
    missing edge looks exactly like an agency that did not report. Measured: 152 distinct
    agency strings across the corpus resolve to 98 actual agencies, with 47 of them split
    across two or three spellings.

    The rule is word-order-insensitive and drops the structural words agencies reorder
    around, then sorts what is left. That merges `Oregon Youth Authority` with `Youth
    Authority, Oregon` and `Geology & Mineral Industries, Department of` with `Department of
    Geology and Mineral Industries`.

    IT IS DELIBERATELY CONSERVATIVE. All 47 groups it merges were inspected and every one is
    the same body under a reordered name. It leaves `Psychologist Examiners, Board of` apart
    from `Board of Psychology`, and `District Attorneys and Their Deputies` apart from
    `District Attorneys` -- those are renames or scope changes, and deciding they are the
    same agency is curation, not a mechanical rule. A wrong merge would attribute one
    agency's performance to another, which is worse than the missing edge this fixes.

    `agency` itself is untouched. The cover page's wording is what the document says and
    stays the served value; this is the derived key beside it, the same way `year_source`
    and `text_source` record how a value was obtained rather than altering it.
    """
    s = re.sub(r"[^a-z0-9 ]", " ", (name or "").lower())
    s = re.sub(r"\b(department|dept|of|the|oregon|state|board|commission|office|division"
               r"|bureau|and|their)\b", " ", s)
    return "-".join(sorted(s.split()))


_CROSSWALK: dict | None = None


def _crosswalk_entry(key: str) -> dict | None:
    """The raw crosswalk mapping entry for an agency_key, or None if unmapped or unrecorded.

    Read from `_meta/agency-crosswalk.yml`, which is curated and validated separately by
    src/link_agency_registry.py. Lazily, because most runs of this ingester never need it and
    a missing crosswalk must not stop a corpus from being ingested -- the crosswalk is
    derived FROM the corpus, so requiring it here would be circular on a first ingest.

    Deliberately silent on a miss. An unmapped agency is a recorded decision in that file,
    not an error here, and stamping a null would put a claim in frontmatter that the
    crosswalk deliberately declines to make.
    """
    global _CROSSWALK
    if _CROSSWALK is None:
        p = ROOT / "_meta" / "agency-crosswalk.yml"
        _CROSSWALK = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.is_file() else {}
    entry = (_CROSSWALK.get("mapping") or {}).get(key or "")
    return entry if isinstance(entry, dict) and entry.get("slug") else None


# The frontmatter fields a crosswalk entry can justify BEYOND the slug and corpus name --
# each included only when the entry actually carries it. src/check_guardrails.py's
# check_registry_link_agrees() imports this same table to verify a document against the
# crosswalk field-for-field, so a field added here cannot silently go unverified there
# (oregon-kpm#44 review: the two lists had drifted apart once already). `agency_registry_slug`
# and `agency_registry_corpus` are not in this table -- they are always present whenever an
# entry exists at all, not "present where the entry happens to carry it" like these three.
REGISTRY_STAMP_FIELDS = (
    ("agency_registry_basis", "basis"),
    ("agency_registry_reviewed_by", "reviewed_by"),
    ("agency_registry_reviewed_on", "reviewed_on"),
)


def registry_stamp(key: str) -> dict:
    """Every frontmatter field this agency's crosswalk entry justifies, or {} if unmapped.

    oregon-kpm#44: the crosswalk records not just the ERF slug but HOW the join was made --
    `basis: exact` is a mechanical name match; `alias`/`successor` is a human asserting two
    differently-named bodies are one agency, occasionally with `reviewed_by`/`reviewed_on`
    recording who and when. Before this, only the slug reached frontmatter and the basis
    stayed locked in `_meta/agency-crosswalk.yml` -- a reader could not tell a match from a
    judgement. Everything here is READ from `_crosswalk_entry(key)`, the same lookup the
    slug itself comes from, so this cannot disagree with the slug it stamps beside it.

    `basis`, `reviewed_by` and `reviewed_on` (REGISTRY_STAMP_FIELDS, above) are each included
    only when the crosswalk entry actually carries them. A `basis`-less entry stamping
    `agency_registry_basis: null` would read as a value rather than as nothing, and a blank
    `reviewed_by`/`reviewed_on` would read as "nobody reviewed this" exactly as wrongly as a
    fabricated one would read as "someone did".
    """
    entry = _crosswalk_entry(key)
    if not entry:
        return {}
    out = {
        "agency_registry_slug": entry["slug"],
        "agency_registry_corpus": "executive-regulatory-frameworks",
    }
    for field, ck in REGISTRY_STAMP_FIELDS:
        if entry.get(ck):
            out[field] = entry[ck]
    return out


def build_document(src: dict, text: str, sha: str, year: str, agency: str,
                   agency_source: str, missing_anchors: list[str],
                   year_disagrees: str | None, text_source: str = "pdf-text",
                   ocr_provenance: str | None = None) -> str:
    rid = src["_id"]
    status = src.get("measure_status") or "approved"
    code = src.get("agency_code")
    citation = f"APPR {code or slug(agency)[:24].upper()} {year}"

    # FIRST, so it is not buried behind an anchor note. A reader scanning conversion_notes
    # needs to learn "this text came from a machine reading an image" before anything else
    # in the field.
    notes = [ocr_provenance] if ocr_provenance else []
    if missing_anchors:
        notes.append("missing expected anchors: " + ", ".join(missing_anchors))
    # The notes below follow the anchor clause; their openings are NOTES_AFTER_ANCHORS, in
    # this order, and `--rederive` reads that tuple to put a recomputed anchor clause back
    # in the same place. Change the order here and in the tuple together (a test builds a
    # document with both and compares).
    if year_disagrees:
        notes.append(f"{NOTES_AFTER_ANCHORS[0]} {year_disagrees}; the document "
                     f"states {year} and the document wins")
    if agency_source != "document":
        notes.append(f"{NOTES_AFTER_ANCHORS[1]} {agency_source}, not the document's own "
                     f"cover page")

    fm = {
        "schema_version": 1,
        "corpus": "oregon-kpm",
        "jurisdiction": "oregon",
        "id": rid,
        "title": f"{agency or 'Unnamed agency'} — Annual Performance Progress Report, "
                 f"Reporting Year {year}",
        "doc_type": "performance_report",
        "citation": citation,
        "authority_level": "agency_report",
        "issuing_body": agency or "Unnamed agency",
        "agency": agency or None,
        # Derived identity, NOT a replacement for `agency`. See agency_key(): the stated name
        # varies year to year and the series chain is keyed on this instead.
        "agency_key": agency_key(agency) or None,
        # The SAME agency in the executive-regulatory-frameworks registry, where it is a
        # first-class entity with an OAR chapter, a governance class and a citation basis.
        # Written only when the crosswalk maps it; omitted entirely otherwise, because
        # `null` would read as "this agency has no counterpart" when the honest state is
        # recorded next door in _meta/agency-crosswalk.yml's `unmapped` with a reason.
        #
        # The slug is a REFERENCE, not a copy. ERF's name, governance and hierarchy stay in
        # ERF; duplicating them here would create a second source of truth that drifts,
        # which is the failure `siblings:` exists to avoid.
        #
        # `agency_registry_basis` (and reviewed_by/reviewed_on where the crosswalk has them)
        # travel alongside the slug for the same reason: a mechanical `exact` match and a
        # human `alias`/`successor` judgement are different claims, and the slug alone does
        # not say which one this is. See registry_stamp(), oregon-kpm#44.
        **registry_stamp(agency_key(agency)),
        "agency_code": code,
        # From the DOCUMENT, per the module docstring. year_source says so explicitly so a
        # reader never has to guess whether a year was stated or inferred.
        "reporting_year": year,
        "year_source": "document",
        # HOW THE `## Full text` BODY WAS OBTAINED. `pdf-text` means the PDF's own text
        # layer; `ocr` means there was none and a machine read the image.
        #
        # This is the same job year_source does one line up, and it exists for the same
        # reason: without it, six documents whose text was GUESSED FROM PIXELS are
        # indistinguishable from 773 whose text was read from the file. OCR of these scans
        # is good but not clean -- the DOGAMI report yields "pernitted rrine sites" for
        # "permitted mine sites" -- and 9,000 characters of mostly-right text is more
        # dangerous than none, because it reads as authoritative.
        "text_source": text_source,
        "filename_year": src.get("reporting_year"),
        # NOT a boolean and NOT a doc_type split. An APPRProposed_ file reports measures
        # PROPOSED to the Legislature rather than ones it has approved; for some
        # agency-years it is the only file that exists. Reading a proposed target as an
        # approved one is a wrong answer about what the agency was actually held to.
        "measure_status": status,
        "source_url": src["url"],
        "source_filename": src["filename"],
        "source_format": "pdf",
        "retrieved": time.strftime("%Y-%m-%d"),
        "source_sha256": sha,
        "status": "current",
        "content_mode": "verbatim",
        # 789 source PDFs at ~1.5 MB each is over a gigabyte, and the toolkit's supported
        # way to say "we did not commit the binary" is this. Nothing is weakened: with a
        # committed .txt, source_sha256 still verifies against that text and the full-text
        # coverage check still runs. What is lost is the archival copy, and that is a real
        # cost here -- 41 manifest URLs already 404.
        "snapshot_policy": "hash-only",
        "conversion_notes": "; ".join(notes),
        "maintainer": "@morficflux",
        # Written EMPTY on purpose: the schema requires both keys and a human sets them at
        # PR approval. An ingester that stamps a verification it did not perform is worse
        # than a blank.
        "last_verified": "",
        "verified_by": "",
        "relationships": {"implements": [], "implemented_by": [],
                          "references_external": [], "related": [], "supersedes": []},
        "tags": ["kpm", "performance", f"ry{year}"],
    }
    head = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True, width=100).rstrip()

    parts = [f"---\n{head}\n---\n", "## At a glance\n"]
    parts.append(
        f"**{citation}** — {agency or 'Unnamed agency'}, Reporting Year {year}\n\n"
        f"- Agency: {agency or 'not stated'}\n"
        f"- Reporting year: {year} (stated in the document)\n"
        f"- Measures reported as: {'proposed to the Legislature' if status == 'proposed' else 'legislatively approved'}\n"
        f"- Source file: `{src['filename']}`\n\n"
        # NOT a blockquote: `>` is reserved for text quoted FROM the report, and rendering
        # our own caveat that way would make it read as the agency's words.
        "_NON-AUTHORITATIVE copy. Every target, actual and green/yellow/red assessment "
        "below is THE AGENCY'S OWN REPORT ON ITSELF, not an independent finding and not a "
        "statement that a program worked. The reporting year is not the data collection "
        "period; read each measure's stated period before attaching a number to a year. "
        "Verify at the source URL._\n")
    if text_source == "ocr":
        parts.append(
            "\n_This document had NO TEXT LAYER: the source PDF is a scan. The full text "
            "below was produced by OCR (ocrmypdf/tesseract) and is a MACHINE READING OF AN "
            "IMAGE, not the document's own text. Expect character-level errors in both "
            "words and figures, and treat every number below as unverified against the "
            "source. `source_sha256` hashes the original PDF, not this transcription._\n")
    parts.append("\n## Full text\n\n" + text + "\n")
    return "\n".join(parts)


def main() -> int:
    # lazy: see the note beside the module's imports
    from corpus_toolkit.repo import content_hash, hash_snapshot
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--years", help="comma-separated reporting years to ingest")
    ap.add_argument("--only", metavar="DOC_ID")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--refetch", action="store_true")
    ap.add_argument("--rederive", action="store_true",
                    help="OFFLINE: re-read every STORED pdf with the current text rules and "
                         "rewrite only each report's Full text, source_sha256 and anchor "
                         "note. Never fetches, never writes the manifest, never deletes; a "
                         "report with no stored PDF is left untouched (oregon-kpm#94)")
    ap.add_argument("--pdf-dir", type=Path, metavar="DIR",
                    help="with --rederive: where the stored PDFs are (they are gitignored; "
                         "default _meta/snapshots)")
    ap.add_argument("--ocr", action="store_true",
                    help="OCR PDFs that have no text layer (needs ocrmypdf + tesseract-ocr)")
    args = ap.parse_args()

    if args.rederive:
        result = rederive_all(SNAPSHOTS, OUT_DIR, only=args.only, pdf_dir=args.pdf_dir)
        print(f"{len(result['rederived'])} re-derived, {len(result['no-pdf'])} left as "
              f"committed (no stored PDF), {len(result['refused'])} refused (re-reading "
              f"far shorter than the committed text).")
        for rid in result["no-pdf"]:
            print(f"  no stored PDF: {rid}")
        for rid in result["refused"]:
            print(f"  refused: {rid}")
        return 1 if result["refused"] else 0

    # Loaded once, kept in full (not just the filtered subset below), so a source's
    # dict here is the SAME object that ends up in manifest_data["sources"] -- mutating
    # `src["sha256"]` in the ingestion loop mutates this list too, and _write_manifest()
    # can serialize it back out with everything else (including sources this run did
    # not touch) preserved exactly as loaded.
    manifest_data = yaml.safe_load(MANIFEST.read_text())
    sources = manifest_data["sources"]
    for s in sources:
        s["_id"] = slug(s["filename"])

    if args.years:
        want = {y.strip() for y in args.years.split(",")}
        # Filter on the manifest's filename-derived year. Documents whose year is unknown
        # until the PDF is read are INCLUDED so they can be resolved rather than skipped
        # forever by a filter that depends on the thing being resolved.
        sources = [s for s in sources
                   if str(s.get("reporting_year")) in want or not s.get("reporting_year")]
    if args.only:
        sources = [s for s in sources if s["_id"] == args.only] or sys.exit(
            f"no manifest source with id {args.only!r}")
    if args.limit:
        sources = sources[:args.limit]

    OUT_DIR.mkdir(exist_ok=True)
    SNAPSHOTS.mkdir(parents=True, exist_ok=True)
    ok = failed = skipped = 0
    disagreements: list[str] = []

    for i, src in enumerate(sources, 1):
        rid = src["_id"]
        try:
            pdf = SNAPSHOTS / f"{rid}.pdf"
            fresh = not pdf.is_file() or args.refetch
            fetch_pdf(src["url"], pdf, args.refetch)
            text, first_page = extract_text(pdf)
            text_source = "pdf-text"
            ocr_provenance = None

            # OCR IS OPT-IN AND LAST-RESORT. It runs only when the PDF has no text layer at
            # all, never to "improve" a document that already extracted -- OCR output is a
            # MACHINE READING of an image, not the source's own text, and substituting it
            # for text that exists would be a silent downgrade in provenance.
            if len(text) < 500 and args.ocr:
                ocr = SNAPSHOTS / f"{rid}.ocr.pdf"
                if ocr_pdf(pdf, ocr, force_rotate=False):
                    text, first_page = extract_text(ocr)
                    # A rotated scan OCRs to fluent-looking nonsense that passes every
                    # length check, so the retry is keyed on the reporting year -- the one
                    # value in the document we can verify independently of the OCR.
                    if not find_reporting_year(first_page, text) \
                            and ocr_pdf(pdf, ocr, force_rotate=True):
                        text, first_page = extract_text(ocr)

                    # CORROBORATION IS A CONDITION OF PROMOTION, NOT A REPORT ON IT.
                    # A single engine's reading is unverifiable -- there is nothing to check
                    # it against -- so text that cannot be corroborated does not enter the
                    # corpus at all. Failing closed matters more than the six documents do:
                    # the failure mode of failing open is a fabricated number carrying the
                    # agency's authority, which is the one thing this corpus exists not to do.
                    from ocr_corroborate import (notes as ocr_notes, paddle_text, score,
                                                 vocabulary)
                    cross = paddle_text(pdf, CACHE / "ocr-pages" / rid)
                    if cross is None:
                        raise ValueError(
                            "OCR produced text but the second engine is unavailable "
                            "(pip install paddleocr) — refusing to promote uncorroborated OCR")
                    s = score(text, cross, vocabulary())
                    if not (s["gate_ok"] and s["agree_ok"]):
                        raise ValueError(
                            f"OCR failed the two-engine bar: {s['words']} words, "
                            f"{s['dict_ratio']:.0%} dictionary-recognizable, "
                            f"{s['agreement']:.0%} cross-engine agreement "
                            f"(need >={MIN_WORDS}w, >={MIN_DICT_RATIO:.0%}, "
                            f">={MIN_AGREEMENT:.0%})")
                    ocr_provenance = ocr_notes(s)
                    text_source = "ocr"

            if len(text) < MIN_CHARS:
                raise ValueError(f"only {len(text)} chars extracted — scanned or broken PDF")

            year = find_reporting_year(first_page, text)
            if not year:
                skipped += 1
                print(f"  [{i}/{len(sources)}] {rid}  SKIPPED: no 'Reporting Year' in the "
                      f"document and none derivable", file=sys.stderr)
                continue

            fy = src.get("reporting_year")
            disagrees = str(fy) if fy and str(fy) != year else None
            if disagrees:
                disagreements.append(f"{src['filename']}: filename {fy} vs document {year}")

            agency, agency_source = find_agency(first_page, src.get("agency"))
            missing = missing_anchors(text)

            (SNAPSHOTS / f"{rid}.txt").write_text(text, encoding="utf-8")
            # From the OCR'd copy where there was no text layer -- the original has no text
            # to lay out, and Stage 3 must read the same document the body came from.
            write_layout(SNAPSHOTS / f"{rid}.ocr.pdf" if text_source == "ocr" else pdf, rid)
            sha = hash_snapshot(rid, "pdf", SNAPSHOTS)
            (OUT_DIR / f"{rid}.md").write_text(
                build_document(src, text, sha, year, agency, agency_source, missing,
                               disagrees, text_source, ocr_provenance),
                encoding="utf-8")
            ok += 1
            # oregon-kpm#43 ("Key interfaces -> The ingester"): keep the drift-detection
            # baseline current as of what was ACTUALLY ingested, rather than leaving it
            # to whatever the last scheduled `corpus-detect-changes --record-baseline`
            # run happened to see. Same function the detector itself compares against
            # (`content_hash()`), over the JUST-FETCHED raw bytes -- a DIFFERENT stream
            # from `sha` above (hash_snapshot() over the committed .txt, which becomes
            # frontmatter source_sha256). Both are legitimate; they answer different
            # questions. See _meta/source-manifest.yml note 6. Written back immediately,
            # not batched to the end of the run, so a partial run (--limit, a later
            # source failing) still persists the baselines it did establish.
            baseline = content_hash(pdf.read_bytes(), "pdf")
            if src.get("sha256") != baseline:
                src["sha256"] = baseline
                _write_manifest(manifest_data)
            flag = "  ANCHORS:" + ",".join(missing) if missing else ""
            print(f"  [{i}/{len(sources)}] {rid}  RY{year}  {len(text):>7,} chars{flag}")
            if fresh:
                time.sleep(1.5)        # polite: this host serves at ~120 KB/s
        except Exception as e:                      # noqa: BLE001 — reported, not hidden
            failed += 1
            print(f"  [{i}/{len(sources)}] {rid}  FAILED: {type(e).__name__}: {e}",
                  file=sys.stderr)

    print(f"\n{ok} ingested, {skipped} skipped, {failed} failed.")
    if disagreements:
        print(f"\n{len(disagreements)} filename/document year disagreement(s) — the "
              f"document won in every case:")
        for d in disagreements[:20]:
            print(f"  {d}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
