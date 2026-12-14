# Changelog — Oregon Key Performance Measures — Annual Performance Progress Reports

Keep a Changelog format; ISO dates. Change types: Added, Source-Updated,
Superseded, Repealed, Removed, Verified, Fixed, Security.
Repo-curation dates only — official effective dates live in frontmatter.

## [Unreleased]

### Added
- 2026-12-13 — oregon-kpm#105 (corpus-toolkit#256): the `Dockerfile` builds the semantic (vector) index in
  the image build, on the pinned static CPU model, instead of mounting a GPU-built one. Stage 1 fetches the model
  (`corpus-fetch-semantic-model`, checked against the new `_meta/semantic-model.manifest.json`) and builds the
  index (`corpus-build-semantic-index`); the serving image copies only `/embeddings`, sets
  `CORPUS_EMBEDDINGS_DIR` and `CORPUS_SEMANTIC_DIR`, holds no model and no `model2vec`, and its build fails
  unless the index covers exactly the documents the image holds. `_meta/corpus.yml` now names `semantic_backend`
  (`model2vec`), `semantic_model` (`minishlab/potion-retrieval-32M`) and `semantic_model_revision` (a commit).
  Stage 1's toolkit install is derived from `requirements.txt` (still the only pin site; v1.41.0, unchanged).
  Queries need `CORPUS_SEMANTIC_ENCODER_URL` at run time, pointing at an encoder that serves that model; without
  it search is keyword-only. `tests/test_image_embeddings.py` pins the Dockerfile text and the manifest. `_meta/embeddings/` stays
  gitignored and dockerignored as a local development copy only.

### Fixed
- 2026-12-11 — oregon-kpm#87: `src/enumerate_kpm.py --check` can now escalate an inconclusive
  fetch that repeats. New flags `--record-out FILE` (write the requests that failed this run,
  with reason and date, as JSON) and `--previous-record FILE` (read last run's). A request
  inconclusive in this run AND in the previous record fails the job with one `::error::` per
  request naming both dates and both reasons; inconclusive once still only warns (owner decision
  2026-11-18, #86). A missing, unreadable or wrong-shaped record is "no previous run" with a
  `::notice::`, never a failure. A request is identified by its failure line up to the reason
  (`verify <url>`, `range-probe <url>`, `search '<q>' start=<n>`); a request that did not fail
  this run is dropped from the record. There is no threshold on the number of failed requests:
  the two-in-a-row rule is the whole test. The `source-manifest` job in `scheduled.yml` now
  passes both flags: the record is carried as a workflow ARTIFACT (`source-manifest-record`; a
  cache is evicted after 7 days without access and a weekly job sits at that limit), fetched by
  `src/fetch_previous_record.sh` with `gh` and the default token (`actions: read`) from only the
  newest earlier scheduled run on main (no record there is "no previous run", never an older
  one), and uploaded with `if: always()` so a run that failed on the escalation still records.
  Only scheduled runs read or write it: a manual dispatch checks without touching the record, so
  a same-day re-run cannot escalate against itself. A run that crashed before writing a record
  uploads nothing. The record lives in `RUNNER_TEMP`, outside the checkout.
  `tests/test_source_manifest_wiring.py` reads the workflow and fails if the job stops passing
  the flags, stops fetching before the check, or stops uploading with `if: always()` on the
  schedule only, and runs the fetch script against a fake `gh`. The monthly drift cron (1st of the
  month) also runs this job and is part of the record chain, so "two runs in a row" can mean
  runs 1 to 6 days apart, not only a week; owner decision open: gate restore and upload on
  `github.event.schedule == '0 14 * * 1'` if only weekly runs should count. Refs #87.
- 2026-12-04 — oregon-kpm#94: the ingester no longer deletes source text from `## Full text`.
  Cause: two filters in `src/ingest_kpm.py`. `is_page_number` dropped every line that was only
  1-3 digits, wherever it sat (these reports are browser prints with no page numbers, so the
  lines are table values, footnote markers and subscripts), and `page_furniture` dropped any
  top/bottom line repeated on more than half the pages, which in a one-KPM-per-page report is
  the report's own labels. Now only (1) a line that continues a page counter learned from the
  document and (2) a repeated top/bottom line that is also print chrome (URL, printed date,
  `KPM - View Report`) are removed. Re-measured on the PDFs (each
  hash-verified against the manifest; the 84 reports added for #91 were re-fetched
  sequentially with the ingester's own `fetch_pdf`, one try each, 84 of 84 matching the
  manifest sha256): re-run on all 869 PDFs (the six OCR documents from their `.ocr.pdf`), the
  old rules removed 29,790 lines from 866 documents; the new rules remove 55 lines from 3 documents (25 page numbers in
  `dlcdappr2016-final`, 30 print headers in two). Re-derivation restored 29,735 lines in 865
  of the 869 documents (0 lines lost; 4 unchanged), checked per document with whitespace
  removed (old text is a subsequence of new): 22,150 bare 1-3 digit lines (854 documents; 2,369
  of them in the 84 #91 reports, matching the issue), 5,792 chart-legend lines (629), 877
  `Data Collection Period` labels (105), 579 `Factors Affecting Results` (83), 210 `How Are
  We Doing` (31) and 127 other repeated content lines (14). The issue estimated about 758 of
  869 documents; measured, it is 865. Added `python3 src/ingest_kpm.py --rederive [--pdf-dir
  DIR]`, an offline re-read of stored PDFs that rewrites only each report's `## Full text`,
  `source_sha256` and the anchor clause of `conversion_notes`, and never fetches, writes the
  manifest or deletes a report. `build_series.py` now skips the restored legend line (it
  opened phantom runs and orphaned Targets). `_meta/series.json`: rows 54,620 -> 54,606 (14
  phantom duplicate rows gone, no actual or target changed), `rows_without_collection_period`
  6,113 -> 85, measure keys 1,831 -> 1,658 (titles no longer swallow the period and trend
  lines). Review follow-ups on the same change: `--rederive` now skips an OCR report whose
  `.ocr.pdf` is not in the PDF folder (it used to fall back to the textless original and write
  an empty `## Full text`) and refuses, writing nothing, any re-reading under 500 characters or
  under 90% of the committed text (over all 869 reports new/old length is 1.0 to 1.36, so
  nothing legitimate is near it). The six OCR reports' `conversion_notes` quoted figure counts
  and agreement rates measured on the text as ingested before this fix; they now say so,
  state how many figures the text holds now and that the restored ones were NOT checked by a
  second engine (the rates themselves are unchanged: Paddle was not re-run, only page images
  are cached; amended by `ocr_corroborate.restoration_notes` through `--rederive`). Known
  limit of the page-counter rule, not fixed: a real value that is the first or last line of
  a page, in counter shape, and continues a count shared by most pages, cannot be told from a
  page number by position, and no coverage condition helps (it would fail open on documents
  with an unnumbered cover). Measured on all 873 stored PDFs it occurs nowhere; the only
  counter removals are the 25 numbers in `dlcdappr2016-final`.
- 2026-12-04 — oregon-kpm#97 follow-up, a correction to the record only: no source,
  baseline or manifest entry changes. #97 described the five sources `DRIFT.md` lists as
  changed since 2026-11-01 (`APPR_DPSST_2017-09-30`, `APPR_ODOE_2025-09-29`,
  `APPR_OSP_2023-09-26`, `APPR_PDSC_2017-09-21`, `LPRO KPM Report 2021`) as "removed upstream".
  The evidence does not support that. The detector raises on a non-2xx status, so both "changed"
  observations (2026-11-01 and 2026-12-02, each with the same new hash) were 2xx responses. The
  link checker's 404s came later: lychee accepted all five at 06:10Z on 2026-12-04 (it
  accepts 200/203/206/429, so that does not show a document was served) and failed them at
  14:44Z. On 2026-12-04 from 15:27Z to 15:34Z, `www.oregonlegislature.gov` gave
  the same 101-byte 404 for every path tried, including its root, an invented filename, and
  sources the 12-02 run marked unchanged (`APPR_ODOT_2025-09-25`, `APPR_OSP_2025-09-30`,
  `APPR_PDSC_2016-09-28`, `APPR_LPRO_2020-10-05`). That outage says nothing about any one
  document. All five stay listed as changed. No `--record-baseline=refresh`, no re-ingest, and
  no `src/enumerate_kpm.py` run: during the outage its #89 rule would read the host-wide 404 as
  a withdrawal and move live sources to `unreachable:`. `APPR_DPSST_2017-09-30` and
  `APPR_PDSC_2017-09-21` have never had a document here (skipped at Stage 2, no Reporting
  Year), so unless a revised PDF now states one, a change to either can only be accepted as
  a baseline: there is no document text to re-ingest. One cause candidate, **not verified**:
  between the drift run started 2026-10-01 (0 changed of 789) and the one started 2026-11-01
  (these 5 changed of 789) the runner image moved from ubuntu-24.04 to 26.04, so the
  `pdftotext` that `content_hash` hashes went from poppler 24.02 to 26.01; the toolkit stayed
  at 1.36.4 with no change to its hashing code. `detect-upstream-changes.yml@v1` installs an
  unpinned `poppler-utils` on `ubuntu-latest`. Against it, the other 784 sources hashed the
  same under 26.01. Test it once the host serves these PDFs again: hash one under both
  versions (`APPR_PDSC_2017-09-21` should give `c75ecfde…` under 24.02 and `168694d5…` under
  26.01 if extraction is the cause). Re-check each one only when
  a control PDF on the host answers 200 `application/pdf` again.
- 2026-12-03 — oregon-kpm#89: the weekly `source-manifest` job failed 2026-12-01 and 12-02
  because `APPR_OBOP_2022-09-14` dropped out of both discovery feeds while its recorded URL
  still answered 200 `application/pdf`, 858,003 bytes (exactly the recorded `bytes`), and the
  check wanted its baseline removed. `src/enumerate_kpm.py` now asks a recorded baseline's
  own URL before dropping it: still a PDF keeps the committed entry with a `::warning` naming
  the id (discovery missed it); a definitive 404/410 drops it and fails as before; anything
  that cannot tell (timeout, refusal, 5xx, 403, a block page) keeps it with a warning and
  does not fail. A source missing from a listing is not a withdrawal.
- 2026-11-18 — the weekly `source-manifest` job failed 2026-10-26, 11-02, 11-09 and 11-16
  with "neither current nor stale" and was never a statement about staleness. The one
  request that failed after its retries each time was `HEAD /lfo/APPR/Forms/AllItems.aspx`,
  a SharePoint library view that search now returns under `/lfo/APPR/` and that the host
  answers by dropping the connection (a search-page 503 in each run recovered on its first
  retry). `src/enumerate_kpm.py` no longer verifies library views (`is_library_view`), and
  an inconclusive `--check` now emits one `::warning::` per failed request and exits 0;
  real staleness still exits 1, and a write run on a partial fetch still exits 1.
- 2026-09-28 — the weekly `source-manifest` job can finish, and says so honestly when it
  cannot. It had not passed since it was added (2026-08-27): cancelled at its 60-minute
  limit four weeks running, then crashed on 2026-09-28 when the Legislature's search feed
  dropped the connection (`RemoteDisconnected` is not a URLError). `src/enumerate_kpm.py`
  now retries 503s and dropped connections with backoff; a request that still fails is
  recorded, and a run that saw only part of upstream refuses to write or compare the
  manifest instead of reporting an outage as staleness. Timeout 60 → 180 minutes
  (measured ~36 minutes end to end from outside GitHub).
- 2026-09-28 — data.oregon.gov has **removed** Socrata dataset `kvbx-erfw` (404
  `dataset.missing`; absent from the portal catalog), the exact-name index for 2016-2018.
  Its 238 rows are now committed from the Wayback Machine's 2025-08-29 capture at
  `_meta/archive/socrata-kvbx-erfw.json` (sha256 `410aef62…`) and used only when the portal
  answers 404. With them, a live sweep and live verification reproduce the committed
  manifest byte for byte; without them 194 publication dates and 187 agency names drop out.

### Added
- 2026-12-03 — oregon-kpm#91: the publisher began posting 2026 reports (and one 2025 report,
  `APPR_PSRB_2025`), so the weekly `source-manifest` check had failed on a stale manifest.
  Re-measured against a full live enumeration (feed sweep included): **84 sources added** (83
  for reporting year 2026, 1 for 2025; 62 approved, 22 `APPRProposed_`), none removed, none
  changed. `APPR_OBOP_2022-09-14` is still not rediscovered and is kept with its warning (#89).
  `unreachable:` gained `APPR_ERB_2026-07-31.pdf` (404 when verified;
  no replacement found) and lost `APPR_PSRB_2025-09-25.pdf` (404; replaced by the live
  `APPR_PSRB_2025.pdf`). All 84 were ingested with `src/ingest_kpm.py` (text-layer PDFs; none
  needed OCR, none failed): corpus 785 -> 869 documents, manifest 789 -> 873 sources, coverage
  2025 83 -> 84 and a new 2026 group of 83. Derived files regenerated (`_meta/graph.json`,
  `_meta/series.json`, `STATUS.md`). The issue expected 84 for 2026; the live sweep lists 83.
  `src/enumerate_kpm.py` now also partitions its search sweep by 2026 (`YEARS` stopped at 2025).
  The partition years are now derived from the clock (`sweep_years()`: 2013, 2016 through the
  current year plus one), `YEAR_TOKEN` accepts 2013-2099, and the manifest's `years_attempted`
  and `gaps` run to the latest year a report was found, so nothing needs editing each January.
  **Known defects the 84 new documents share with the existing 785.** They were ingested with
  the same `src/ingest_kpm.py`, whose cleaning of `## Full text` is not a verbatim mirror. (1)
  It deletes every line that is only a 1-3 digit number (`is_page_number`), wherever it sits
  on a page, not just page numbers: bare numeric lines, including table values, are lost
  (measured by re-running the ingester's own rules on the 84 local PDFs: 2,369 lines in 82 of
  the 84; across the corpus, 758 of 869 documents have five or more 1-3 digit tokens in their
  `.layout.txt` snapshot that are absent from the `.txt`). (2) Its page-furniture rule strips
  some repeated content lines, e.g. the `Data Collection Period:` line (present in the
  `.layout.txt`, absent from the `.txt` in 81 documents corpus-wide) and some `Factors
  Affecting Results` headings. The `missing expected anchors: Data Collection Period`
  `conversion_notes` on `appr-cjfd-2026-10-01`, `appr-lc-2026-09-29`, `appr-ltco-2026`,
  `appr-omb-2026-07-23`, `appr-pers-2026-09-29` and `apprproposed-ccb-2026-10-02` mean the
  ingester removed the line, not that the source lacks it. `_meta/series.json` is parsed
  from the `.layout.txt` sidecar and was spot-checked in review (10 sampled values against the layout
  text, all matching) as unaffected by (1), but its `data_collection_period` is null for the
  six documents above because of (2). Issue #94 tracks the fix and a full re-ingest
  of all 869 documents; the ingester is deliberately not changed in this entry.
- 2026-09-10 — `src/link_agency_registry.py` records, per agency, HOW its join to the
  ERF registry was made — `basis: exact` (mechanical name match), `alias`/`successor` (a
  human asserted two names denote one body, sometimes with `reviewed_by`/`reviewed_on`) —
  but `src/ingest_kpm.py` stamped only the slug, dropping the basis on the floor: a reader
  of a document's frontmatter could not tell a mechanical match from a human judgement
  (#44). `registry_stamp()` now reads the same crosswalk entry (`_crosswalk_entry()`) the
  slug itself comes from and returns every field it justifies, via a shared
  `REGISTRY_STAMP_FIELDS` table; `agency_registry_basis` (and
  `agency_registry_reviewed_by`/`agency_registry_reviewed_on` wherever the crosswalk
  entry carries them) are stamped alongside `agency_registry_slug`, each omitted rather
  than stamped `null`/blank when the entry does not carry it. Backfilled all 785
  already-committed reports from the same function (not re-derived by hand) so the
  corpus is 785/785 stamped with basis, matching its existing 785/785 slug coverage.
  Measured on this corpus's 96 crosswalk entries at the moment of the fix
  (`python3 -c "..."` over `_meta/agency-crosswalk.yml`): `exact: 72, alias: 18,
  successor: 6` — 24 non-exact joins, not the 15 the issue was filed against; #52 had
  since re-based nine entries between filing and this fix. `check_registry_link_agrees()`
  in `src/check_guardrails.py` imports that same `REGISTRY_STAMP_FIELDS` table and now
  verifies the stamped basis and review metadata against the crosswalk exactly as it
  already verified the slug — symmetrically in both directions, so a document either
  missing a value the crosswalk records or carrying one the crosswalk does not (including
  a reviewer sign-off later retracted from the crosswalk) is flagged, not just the first
  case. `_meta/corpus.yml`'s `mcp.extra_document_fields` now allow-lists all three new
  fields too, so `get_document` actually serves them rather than silently dropping them
  as required-by-our-own-guardrail-but-unreachable. `src/ingest_kpm.py`'s `pypdf` and
  `corpus_toolkit.repo` imports moved from module level to the individual functions that
  need them, so `import ingest_kpm` (what the new tests do) stays hermetic for the
  `unit-tests` CI job, which installs only pyyaml + pytest. Removed the now-dead
  `registry_slug()` wrapper. Added `tests/test_ingest_kpm.py` and
  `tests/test_check_guardrails.py`.
  Out of scope, per the issue: no crosswalk mapping or basis changed, and `unmapped`
  entries correctly stay unstamped.

### Fixed
- 2026-08-27 — Drift detection was inert: `src/enumerate_kpm.py` hardcoded
  `sha256: ""` on every rebuild, silently erasing whatever
  `corpus-detect-changes --record-baseline` had recorded, and the manifest's
  header note never said which function that baseline is (#43). The
  enumerator now reads the current manifest before rebuilding and carries
  each rediscovered source's recorded `sha256` forward by `id`; a genuinely
  new source still starts empty, and a source dropped from this run's
  carry-forward (e.g. an upstream rename) is now reported by count and id
  rather than going quiet. Measured, not assumed: all 789 manifest entries
  carry a non-empty, 64-hex-char `sha256` (789 of them distinct). Live-fetched
  11 sources spanning 2016-2025 (9 text-layer PDFs, 2 image-only OCR scans)
  and confirmed those 11 recorded values equal
  `corpus_toolkit.repo.content_hash()` — the detector's own function — not
  `hash_snapshot()` (frontmatter `source_sha256`, a different stream that
  agrees with the detector only when BOTH fall back to a raw-byte hash, which
  needs under 200 normalized chars of extracted/OCR'd text — not simply "it's
  a scan": this corpus's six image-only scans all carry committed OCR text
  well over that threshold, and none of the six agree). Verified end-to-end
  against the real, unmodified `corpus-detect-changes` v1.31.1 CLI on a
  bounded 5-source sample: a correct baseline reports 0 changed, a
  deliberately wrong one is still caught, and `--record-baseline` seeds an
  empty one correctly and writes only to the working tree. Added
  `tests/test_enumerate_kpm.py` covering the carry-forward behavior.
  `src/ingest_kpm.py` now also writes this baseline back after each document
  it ingests (`content_hash()` over the just-fetched bytes), so it stays
  current as documents are re-ingested rather than only at the next scheduled
  `--record-baseline` run. Regenerated `_meta/source-manifest.yml` from
  source so its header note carries the corrected contract (previously only
  in this file's prose, never committed to the generated artifact itself),
  and wired a `source-manifest.yml --check` step into `scheduled.yml`'s new
  weekly `source-manifest` job (not the per-PR `generated` job in `ci.yml` —
  checking this file means re-verifying ~830 live upstream URLs, the same
  network cost the `links` job already excludes snapshots/reports from, and
  it can drift with no file in this repo touched, which a per-PR gate can
  never catch regardless of cost) so a future drift between the two is
  caught, not silent. A manifest that exists but fails to parse now aborts
  the enumerator instead of being read as "nothing recorded" (which would
  have re-erased every baseline on the next write — this exact bug,
  reproduced inside the function meant to prevent it).

  Not done here, same as before: the 25 open `source-change` issues (#17-#41)
  stay open and #43 stays open — both require this to reach `main`, which is
  a later phase's job, not this follow-up commit's.
- 2026-08-02 — `llms.txt` `## Contents` was still the template's empty stub — an
  advertised agent entry point serving an empty index (corpus-template#16).
  Filled with annotated entries for `reports/`, the extracted KPM time series,
  the agency crosswalk, the source manifest, and the authority graph. Also
  drops a stray double period from the description line.
