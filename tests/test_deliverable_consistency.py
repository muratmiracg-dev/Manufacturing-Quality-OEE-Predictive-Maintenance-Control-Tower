"""The committed workbook and executive deck must show the committed pipeline evidence.

Both files are built by artifact-tool scripts that are not run in CI, so a pipeline
change can leave them quoting an earlier run. These checks read the Office XML directly
(standard library only) and compare the headline figures with artifacts/results.
"""

from __future__ import annotations

import csv
import json
import posixpath
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import pytest

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "artifacts/results"
WORKBOOK = ROOT / "deliverables/excel/Manufacturing_Control_Tower.xlsx"
DECK = ROOT / "deliverables/presentation/Manufacturing_Control_Tower_Executive_Deck.pptx"

SHEET_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
DRAWING_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"


@pytest.fixture(scope="module")
def metrics() -> dict:
    return json.loads((RESULTS / "pipeline_metrics.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def capability() -> list[dict[str, str]]:
    with (RESULTS / "process_capability.csv").open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def _sheet_cells(sheet_name: str) -> dict[str, str]:
    with zipfile.ZipFile(WORKBOOK) as archive:
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        rels = ElementTree.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        targets = {
            rel.get("Id"): rel.get("Target") for rel in rels.iter(f"{{{PKG_REL_NS}}}Relationship")
        }
        sheet = next(
            s for s in workbook.iter(f"{{{SHEET_NS}}}sheet") if s.get("name") == sheet_name
        )
        target = targets[sheet.get(f"{{{REL_NS}}}id")]
        part = target.lstrip("/") if target.startswith("/") else posixpath.join("xl", target)
        root = ElementTree.fromstring(archive.read(part))
    cells = {}
    for cell in root.iter(f"{{{SHEET_NS}}}c"):
        value = cell.find(f"{{{SHEET_NS}}}v")
        if value is not None and value.text is not None:
            cells[cell.get("r")] = value.text
    return cells


def _slide_texts() -> list[str]:
    with zipfile.ZipFile(DECK) as archive:
        names = sorted(
            (n for n in archive.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
            key=lambda n: int(re.search(r"\d+", n).group()),
        )
        slides = []
        for name in names:
            root = ElementTree.fromstring(archive.read(name))
            slides.append(" | ".join(t.text or "" for t in root.iter(f"{{{DRAWING_NS}}}t")))
    return slides


def test_workbook_capability_matches_results(capability: list[dict[str, str]]) -> None:
    cells = _sheet_cells("Capability Data")
    header = list(capability[0])
    for row_number, row in enumerate(capability, start=2):
        assert cells[f"A{row_number}"] == row["product_id"]
        for column, field in zip("BCDEFGHIJ", header[1:], strict=False):
            assert float(cells[f"{column}{row_number}"]) == pytest.approx(float(row[field])), (
                f"Capability Data {column}{row_number} ({field}) is stale"
            )


def test_workbook_model_figures_match_results(metrics: dict) -> None:
    model = metrics["model"]
    threshold = model["validation_metrics"]["threshold"]
    oot = model["oot_metrics"]
    monitoring = _sheet_cells("Model Monitoring")
    assert float(monitoring["C5"]) == pytest.approx(oot["pr_auc"])
    assert float(monitoring["C12"]) == pytest.approx(oot["alert_rate"])
    assert float(monitoring["G7"]) == pytest.approx(threshold)
    assert float(_sheet_cells("Assumptions")["B15"]) == pytest.approx(threshold)
    dashboard = _sheet_cells("Executive Dashboard")["M4"]
    assert f"OOT PR-AUC: {oot['pr_auc']:.4f}" in dashboard
    assert f"OOT Alert Rate: {oot['alert_rate'] * 100:.2f}%" in dashboard


def test_workbook_priorities_match_results(metrics: dict) -> None:
    planner = _sheet_cells("Maintenance Planner")
    priorities = [planner[f"L{row}"] for row in range(5, 17)]
    assert priorities.count("P1") == metrics["decision_support"]["recommendation_counts"]["P1"]


def test_deck_headline_figures_match_results(
    metrics: dict, capability: list[dict[str, str]]
) -> None:
    slides = _slide_texts()
    model = metrics["model"]
    oot = model["oot_metrics"]
    threshold = model["validation_metrics"]["threshold"]
    alert = f"{oot['alert_rate'] * 100:.2f}%"
    assert f"{oot['pr_auc']:.3f}" in slides[1]
    assert alert in slides[1]
    assert f"{threshold:.4f}" in slides[8]
    assert f"{oot['pr_auc']:.4f}" in slides[9]
    assert f"{threshold:.4f}" in slides[9]
    assert alert in slides[9]
    assert alert in slides[14]
    assert f"{oot['pr_auc']:.3f} OOT PR-AUC" in slides[17]
    p1 = metrics["decision_support"]["recommendation_counts"]["P1"]
    assert re.search(rf"\| P1 \| {p1} \|", slides[12])
    for row in capability:
        cpk, ppk = float(row["cpk"]), float(row["ppk"])
        assert re.search(rf"{row['product_id']} \| {cpk:.2f} \| {ppk:.2f}", slides[6]), (
            f"slide 7 capability row for {row['product_id']} is stale"
        )
