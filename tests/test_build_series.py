"""oregon-kpm#94: restoring the chart legend to the full text must not change the series.

The chart legend `actual target` is the source's own text. Before #94 the ingester stripped
it as a repeated footer; now it stays, and on a page where the legend sits BETWEEN an `Actual`
run and its `Target` run (OJD 2019, KPM #3), the parser took it for the start of a new Actual
run: the real Target run was orphaned, targets went null, and phantom `unlabelled run`
sub-measures appeared.

tests/fixtures/ojd_2019_kpm3_block.txt is that block, cut verbatim from the committed
appr-ojd-2019-09-27 snapshot.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import build_series as bs  # noqa: E402

BLOCK = (Path(__file__).parent / "fixtures" / "ojd_2019_kpm3_block.txt").read_text("utf-8")


def parsed():
    return bs.parse_block(BLOCK.split("\n"))


def test_a_legend_between_actual_and_target_does_not_orphan_the_target():
    runs = {r["submeasure"]: r for r in parsed()["runs"]}
    assert runs["Juvenile Delinquency (180 Days)"]["target"] == ["TBD", "TBD", "TBD", "98%", "98%"]
    assert runs["Juvenile Delinquency (180 Days)"]["actual"] == [
        "No Data", "No Data", "No Data", "92.900%", "No Data"]


def test_a_legend_does_not_invent_a_submeasure():
    assert not [r for r in parsed()["runs"] if (r["submeasure"] or "").startswith("unlabelled")]


def test_every_run_still_has_five_actuals_and_five_targets():
    runs = parsed()["runs"]
    # twelve case types: what the parser found in the same block BEFORE #94, when the legend
    # was stripped from the text
    assert len(runs) == 12
    assert all(len(r["actual"]) == 5 and len(r["target"]) == 5 for r in runs)


def test_a_legend_after_the_collection_period_is_not_part_of_the_period():
    """appr-ltco-2025-09-29 KPM #3 prints `actual target` right under the period line."""
    block = (Path(__file__).parent / "fixtures" / "ltco_2025_kpm3_block.txt").read_text("utf-8")
    p = bs.parse_block(block.split("\n"))
    assert p["data_collection_period"] is not None
    assert p["data_collection_period"].startswith("Jul 01 - Jun 30")
    assert "actual" not in p["data_collection_period"].lower()
    assert p["years"][0] == "2021"
