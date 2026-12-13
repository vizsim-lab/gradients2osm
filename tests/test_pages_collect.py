"""
pipeline/pages_collect.py: Welche Kacheln landen auf der Karte (GitHub Pages)?
Die GitHub-API und die veröffentlichte Seite sind hier durch Attrappen ersetzt.
"""

import io
import json
import urllib.error
from pathlib import Path

import pytest

from pipeline import pages_collect as pc
from tests.synthetic import write_archive

SITE = "https://example.org/karte/"
REPO = "owner/repo"


def archive_bytes(tmp: Path, bounds) -> bytes:
    path = tmp / "x.pmtiles"
    write_archive(path, {(0, 0, 0): b"tile"}, bounds)
    return path.read_bytes()


def test_bounds_and_analysis_names(tmp_path):
    (tmp_path / "a.mlt.pmtiles").write_bytes(archive_bytes(tmp_path, (9.03, 48.69, 9.32, 48.87)))
    assert pc.pmtiles_bounds(tmp_path / "a.mlt.pmtiles") == [9.03, 48.69, 9.32, 48.87]
    assert pc.analyse_name("stuttgart_benchmark.mlt.pmtiles") == "stuttgart_benchmark.analyse.json"
    assert pc.analyse_name("x.pmtiles") == "x.analyse.json"


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Attrappen für API, Artefakte und Seite; `state` steuert, was es gibt."""
    tiles = archive_bytes(tmp_path, (13.0, 52.3, 13.8, 52.7))
    state = {"live": {}, "runs": [], "artifacts": {}, "downloads": []}

    def http_get(url):
        name = url[len(SITE):]
        if name in state["live"]:
            return state["live"][name]
        raise urllib.error.HTTPError(url, 404, "nicht da", {}, io.BytesIO())

    def gh_json(path):
        if path.startswith(f"repos/{REPO}/actions/workflows/benchmark.yml/runs"):
            return {"workflow_runs": state["runs"]}
        if path.startswith(f"repos/{REPO}/actions/workflows/gradients.yml/runs"):
            return {"workflow_runs": []}
        raise AssertionError(path)

    def run_artifacts(repo, run_id):
        return [{"name": n, "expired": False} for n in state["artifacts"].get(run_id, [])]

    def download_artifact(repo, run_id, name, dest):
        state["downloads"].append((run_id, name))
        dest.mkdir(parents=True)
        stadt = name[len("benchmark-"):]
        (dest / f"{stadt}_benchmark.mlt.pmtiles").write_bytes(tiles)
        (dest / f"{stadt}_benchmark.analyse.json").write_text("{}")

    monkeypatch.setattr(pc, "http_get", http_get)
    monkeypatch.setattr(pc, "gh_json", gh_json)
    monkeypatch.setattr(pc, "run_artifacts", run_artifacts)
    monkeypatch.setattr(pc, "download_artifact", download_artifact)
    state["tiles"] = tiles
    return state


def run_entry(run_id, branch="feature/x", pr=17, repo=REPO, conclusion="success", started=None):
    created = "2026-12-13T13:00:00Z"
    return {"id": run_id, "head_branch": branch, "created_at": created, "run_started_at": started or created,
            "conclusion": conclusion, "head_repository": {"full_name": repo}, "pull_requests": [{"number": pr}]}


def test_new_benchmarks_come_in_and_the_published_main_dataset_stays(world, tmp_path):
    main = {"id": "haupt", "art": "hauptlauf", "label": "Berlin", "file": "gradients_v03.mlt.pmtiles"}
    world["live"] = {"data/datasets.json": json.dumps([main]).encode(), "data/gradients_v03.mlt.pmtiles": world["tiles"]}
    world["runs"] = [run_entry(7), run_entry(5)]
    world["artifacts"] = {7: ["benchmark-stuttgart"], 5: ["benchmark-berlin", "benchmark-stuttgart"]}
    out = tmp_path / "data"
    datasets = pc.collect(REPO, out, SITE, None)
    by_id = {d["id"]: d for d in datasets}
    assert [d["id"] for d in datasets][0] == "haupt"
    assert by_id["stuttgart_benchmark"]["lauf"] == 7  # der jüngste Lauf je Stadt
    assert by_id["berlin_benchmark"]["lauf"] == 5
    assert by_id["stuttgart_benchmark"]["label"] == "Stuttgart · Benchmark"
    assert by_id["stuttgart_benchmark"]["bbox"] == [13.0, 52.3, 13.8, 52.7]
    assert (out / "stuttgart_benchmark.analyse.json").exists()
    assert by_id["haupt"]["analyse"] is False  # online gab es keine Analyse-Datei
    assert json.loads((out / "regions.json").read_text())[0]["file"] == "gradients_v03.mlt.pmtiles"
    assert sorted(world["downloads"]) == [(5, "benchmark-berlin"), (7, "benchmark-stuttgart")]


def test_expired_artifact_keeps_the_published_city_and_forks_are_ignored(world, tmp_path):
    old = {"id": "stuttgart_benchmark", "art": "benchmark", "label": "Stuttgart · Benchmark",
           "file": "stuttgart_benchmark.mlt.pmtiles", "lauf": 3}
    world["live"] = {"data/datasets.json": json.dumps([old]).encode(),
                     "data/stuttgart_benchmark.mlt.pmtiles": world["tiles"]}
    world["runs"] = [run_entry(9, repo="someone/fork")]
    world["artifacts"] = {9: ["benchmark-stuttgart"]}
    datasets = pc.collect(REPO, tmp_path / "data", SITE, None)
    assert [(d["id"], d["lauf"]) for d in datasets] == [("stuttgart_benchmark", 3)]
    assert world["downloads"] == []


def test_rerun_counts_from_its_last_start_failed_and_running_runs_do_not(world, tmp_path):
    # Die API liefert nach Anlage sortiert. Lauf 6 ist älter als 7, hat aber im
    # zweiten Versuch später gerechnet; 9 ist gescheitert, 10 läuft noch.
    world["runs"] = [
        run_entry(10, conclusion=None),
        run_entry(9, conclusion="failure"),
        run_entry(7, started="2026-12-13T14:00:00Z"),
        run_entry(6, started="2026-12-14T09:00:00Z"),
    ]
    world["artifacts"] = {10: ["benchmark-berlin"], 9: ["benchmark-berlin"], 7: ["benchmark-berlin", "benchmark-stuttgart"],
                          6: ["benchmark-berlin"]}
    datasets = pc.collect(REPO, tmp_path / "data", SITE, None)
    by_id = {d["id"]: d for d in datasets}
    assert by_id["berlin_benchmark"]["lauf"] == 6
    assert by_id["berlin_benchmark"]["stand"] == "2026-12-14"  # Tag des zweiten Versuchs
    assert by_id["stuttgart_benchmark"]["lauf"] == 7
    assert sorted(world["downloads"]) == [(6, "benchmark-berlin"), (7, "benchmark-stuttgart")]


def test_same_run_as_online_is_not_downloaded_again(world, tmp_path):
    prev = {"id": "berlin_benchmark", "art": "benchmark", "label": "Berlin · Benchmark",
            "file": "berlin_benchmark.mlt.pmtiles", "lauf": 5}
    world["live"] = {"data/datasets.json": json.dumps([prev]).encode(),
                     "data/berlin_benchmark.mlt.pmtiles": world["tiles"]}
    world["runs"] = [run_entry(5)]
    world["artifacts"] = {5: ["benchmark-berlin"]}
    datasets = pc.collect(REPO, tmp_path / "data", SITE, None)
    assert [d["id"] for d in datasets] == ["berlin_benchmark"]
    assert world["downloads"] == []
