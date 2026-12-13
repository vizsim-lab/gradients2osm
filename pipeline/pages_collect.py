#!/usr/bin/env python3
"""
Stellt die Kacheln für die Karte auf GitHub Pages zusammen (viz/data).

- Hauptdatensatz: die Kacheln eines Laufs von „Steigungen rechnen“
  (--hauptlauf, Artefakt tiles-<tileset>). Ohne Angabe bleibt der bisher
  veröffentlichte; gibt es noch keinen, der jüngste Lauf mit Artefakt.
- Benchmark-Städte: je Stadt die Kacheln des jüngsten erfolgreichen
  Benchmark-Laufs (Artefakt benchmark-<stadt>, 14 Tage). Ist das Artefakt
  abgelaufen, bleibt der bisher veröffentlichte Stand.

Was schon online ist, liest das Skript von der veröffentlichten Seite (--site),
damit ein abgelaufenes Artefakt nichts von der Karte löscht. Es schreibt
datasets.json (alle Datensätze, für die Auswahl in der Karte und ?datensatz=)
und regions.json (der Hauptdatensatz, wie bisher die Voreinstellung).

Braucht die GitHub-CLI mit GH_TOKEN (actions: read).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STAEDTE = json.loads((ROOT / "pipeline" / "benchmark_staedte.json").read_text(encoding="utf-8"))
PAGES_LIMIT = 950_000_000  # GitHub Pages: höchstens 1 GB je Seite
NON_REGION_JOBS = {"plan", "tiles", "pages", "deploy"}


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# GitHub
# ---------------------------------------------------------------------------


def gh_json(path: str) -> dict:
    out = subprocess.run(["gh", "api", path], check=True, capture_output=True, text=True).stdout
    return json.loads(out)


def run_artifacts(repo: str, run_id: int) -> list[dict]:
    data = gh_json(f"repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100")
    return [a for a in data.get("artifacts", []) if not a.get("expired")]


def successful_runs(repo: str, workflow: str, max_runs: int) -> list[dict]:
    """Erfolgreiche Läufe eines Workflows, der zuletzt gestartete zuerst.

    Nicht über `?status=success`: Ein Lauf, der erst im zweiten Versuch klappt,
    fehlt in dieser Liste (Benchmark Berlin zu #23, 13.12.2026). `conclusion`
    gilt dagegen für den letzten Versuch, `run_started_at` für dessen Start, so
    zählt ein neu gestarteter Lauf als jüngster.
    """
    runs = gh_json(f"repos/{repo}/actions/workflows/{workflow}/runs?per_page={max_runs}")
    ok = [r for r in runs.get("workflow_runs", []) if r.get("conclusion") == "success"]
    return sorted(ok, key=run_stand, reverse=True)


def run_stand(run: dict) -> str:
    """Start des letzten Versuchs (ISO-Zeit), ersatzweise der Anlage des Laufs."""
    return run.get("run_started_at") or run.get("created_at") or ""


def download_artifact(repo: str, run_id: int, name: str, dest: Path) -> None:
    subprocess.run(["gh", "run", "download", str(run_id), "-R", repo, "-n", name, "-D", str(dest)], check=True)


def region_label(repo: str, run_id: int, fallback: str) -> str:
    """Regionen eines alten Laufs ohne meta.json: die Namen seiner Regions-Jobs."""
    try:
        jobs = gh_json(f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100").get("jobs", [])
    except subprocess.CalledProcessError:
        return fallback
    names = [j["name"] for j in jobs if j["name"] not in NON_REGION_JOBS and not j["name"].startswith("pages")]
    return ", ".join(n.replace("-", " ").title() for n in names) or fallback


# ---------------------------------------------------------------------------
# Dateien
# ---------------------------------------------------------------------------


def analyse_name(tiles_file: str) -> str:
    """Wie die Viz: <name>.mlt.pmtiles → <name>.analyse.json"""
    base = tiles_file[: -len(".pmtiles")] if tiles_file.endswith(".pmtiles") else tiles_file
    base = base[: -len(".mlt")] if base.endswith(".mlt") else base
    return f"{base}.analyse.json"


def pmtiles_bounds(path: Path) -> list[float] | None:
    """Ausdehnung aus dem PMTiles-v3-Header: [west, süd, ost, nord]."""
    with path.open("rb") as fh:
        head = fh.read(127)
    if len(head) < 127 or head[:7] != b"PMTiles":
        return None
    values = struct.unpack_from("<iiii", head, 102)
    return [round(v / 1e7, 5) for v in values]


def take(found: Path, name: str, out: Path) -> Path | None:
    """Datei `name` irgendwo unter `found` nach `out` kopieren."""
    hit = next(iter(sorted(found.rglob(name))), None)
    if hit is None:
        return None
    target = out / name
    shutil.copyfile(hit, target)
    return target


def http_get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 (feste https-URL der eigenen Seite)
        return response.read()


# ---------------------------------------------------------------------------
# Was schon veröffentlicht ist
# ---------------------------------------------------------------------------


def live_datasets(site: str | None) -> dict[str, dict]:
    if not site:
        return {}
    try:
        entries = json.loads(http_get(site + "data/datasets.json"))
        return {e["id"]: e for e in entries if isinstance(e, dict) and e.get("id") and e.get("file")}
    except (urllib.error.URLError, ValueError, OSError):
        pass
    try:
        # Seite aus der Zeit vor datasets.json: nur der Hauptdatensatz
        regions = json.loads(http_get(site + "data/regions.json"))
        first = regions[0]
        label = str(first.get("label") or first["id"]).replace("-", " ").title()
        return {"haupt": {"id": "haupt", "art": "hauptlauf", "label": label, "file": first["file"]}}
    except (urllib.error.URLError, ValueError, OSError, KeyError, IndexError):
        return {}


def keep_live(site: str, entry: dict, out: Path) -> bool:
    """Bisher veröffentlichten Datensatz übernehmen (Kacheln, Analyse falls vorhanden)."""
    try:
        (out / entry["file"]).write_bytes(http_get(site + "data/" + entry["file"]))
    except (urllib.error.URLError, OSError) as exc:
        log(f"  {entry['id']}: online nicht lesbar ({exc})")
        return False
    try:
        (out / analyse_name(entry["file"])).write_bytes(http_get(site + "data/" + analyse_name(entry["file"])))
        entry["analyse"] = True
    except (urllib.error.URLError, OSError):
        entry["analyse"] = False
    if not entry.get("bbox"):
        entry["bbox"] = pmtiles_bounds(out / entry["file"])
    log(f"  {entry['id']}: bisheriger Stand bleibt ({entry['file']})")
    return True


# ---------------------------------------------------------------------------
# Neue Kacheln aus Artefakten
# ---------------------------------------------------------------------------


def from_hauptlauf(repo: str, run_id: int, out: Path, tmp: Path) -> dict | None:
    arts = [a for a in run_artifacts(repo, run_id) if a["name"].startswith("tiles-")]
    if not arts:
        return None
    name = arts[0]["name"]
    tileset = name[len("tiles-"):]
    dest = tmp / f"{run_id}-{name}"
    download_artifact(repo, run_id, name, dest)
    tiles = take(dest, f"{tileset}.mlt.pmtiles", out)
    if tiles is None:
        log(f"  Lauf {run_id}: {name} ohne {tileset}.mlt.pmtiles")
        return None
    has_analyse = take(dest, analyse_name(tiles.name), out) is not None
    meta_file = next(iter(sorted(dest.rglob(f"{tileset}.meta.json"))), None)
    meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file else {}
    run = gh_json(f"repos/{repo}/actions/runs/{run_id}")
    label = meta.get("label") or region_label(repo, run_id, tileset)
    log(f"  haupt: {tiles.name} aus Lauf {run_id} ({label})")
    return {
        "id": "haupt", "art": "hauptlauf", "label": label, "file": tiles.name, "analyse": has_analyse,
        "lauf": int(run_id), "stand": run_stand(run)[:10],
        "varianten": bool(meta.get("varianten")), "bbox": pmtiles_bounds(tiles),
    }


def latest_benchmark_artifacts(repo: str, max_runs: int = 100) -> dict[str, tuple[dict, dict]]:
    """Je Stadt (run, artifact) des jüngsten erfolgreichen Benchmark-Laufs aus diesem Repository."""
    found: dict[str, tuple[dict, dict]] = {}
    for run in successful_runs(repo, "benchmark.yml", max_runs):  # zuletzt gestartet zuerst
        if (run.get("head_repository") or {}).get("full_name") != repo:
            continue  # keine Kacheln aus Forks auf die Seite
        for art in run_artifacts(repo, run["id"]):
            stadt = art["name"][len("benchmark-"):] if art["name"].startswith("benchmark-") else None
            if stadt in STAEDTE and stadt not in found:
                found[stadt] = (run, art)
        if len(found) == len(STAEDTE):
            break
    return found


def from_benchmark(repo: str, stadt: str, run: dict, art: dict, out: Path, tmp: Path) -> dict | None:
    did = f"{stadt}_benchmark"
    dest = tmp / f"{run['id']}-{art['name']}"
    download_artifact(repo, run["id"], art["name"], dest)
    tiles = take(dest, f"{did}.mlt.pmtiles", out)
    if tiles is None:
        log(f"  {did}: Artefakt ohne Kacheln")
        return None
    has_analyse = take(dest, analyse_name(tiles.name), out) is not None
    prs = run.get("pull_requests") or []
    log(f"  {did}: aus Lauf {run['id']} ({run.get('head_branch')})")
    return {
        "id": did, "art": "benchmark", "label": f"{STAEDTE[stadt]['name']} · Benchmark", "file": tiles.name,
        "analyse": has_analyse, "lauf": int(run["id"]), "stand": run_stand(run)[:10],
        "pr": prs[0]["number"] if prs else None, "zweig": run.get("head_branch"), "varianten": True,
        "bbox": pmtiles_bounds(tiles),
    }


# ---------------------------------------------------------------------------


def collect(repo: str, out: Path, site: str | None, hauptlauf: int | None, dry_run: bool = False) -> list[dict]:
    out.mkdir(parents=True, exist_ok=True)
    known = live_datasets(site)
    log(f"Online: {', '.join(sorted(known)) or 'nichts'}")
    datasets: list[dict] = []
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)

        # Hauptdatensatz
        haupt = None
        if hauptlauf:
            haupt = None if dry_run else from_hauptlauf(repo, hauptlauf, out, tmp)
            if dry_run:
                log(f"  haupt: würde Lauf {hauptlauf} nehmen")
        if haupt is None and "haupt" in known and not dry_run:
            haupt = known["haupt"] if keep_live(site, known["haupt"], out) else None
        if haupt is None and not hauptlauf:
            for run in successful_runs(repo, "gradients.yml", 50):
                if any(a["name"].startswith("tiles-") for a in run_artifacts(repo, run["id"])):
                    if dry_run:
                        log(f"  haupt: würde Lauf {run['id']} nehmen")
                        break
                    haupt = from_hauptlauf(repo, run["id"], out, tmp)
                    if haupt:
                        break
        if haupt:
            datasets.append(haupt)

        # Benchmark-Städte
        found = latest_benchmark_artifacts(repo)
        for stadt in STAEDTE:
            did = f"{stadt}_benchmark"
            prev = known.get(did)
            entry = None
            if stadt in found:
                run, art = found[stadt]
                if dry_run:
                    log(f"  {did}: würde Lauf {run['id']} nehmen ({run.get('head_branch')})")
                    continue
                if prev and prev.get("lauf") == run["id"] and keep_live(site, prev, out):
                    entry = prev
                else:
                    entry = from_benchmark(repo, stadt, run, art, out, tmp)
            if entry is None and prev and not dry_run and keep_live(site, prev, out):
                entry = prev
            if entry:
                datasets.append(entry)

    if dry_run:
        return datasets
    total = sum(f.stat().st_size for f in out.glob("*") if f.is_file())
    if total > PAGES_LIMIT:
        raise SystemExit(f"Kacheln zusammen {total / 1e6:.0f} MB – zu groß für GitHub Pages (höchstens 1 GB)")
    (out / "datasets.json").write_text(json.dumps(datasets, ensure_ascii=False, indent=1), encoding="utf-8")
    if datasets:
        main = datasets[0]
        (out / "regions.json").write_text(json.dumps(
            [{"id": main["id"], "label": main["label"], "file": main["file"], "attribution": "mapterhorn"}],
            ensure_ascii=False), encoding="utf-8")
    log(f"{len(datasets)} Datensätze, {total / 1e6:.1f} MB")
    return datasets


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", type=Path, default=ROOT / "viz" / "data")
    p.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "vizsim-lab/gradients2osm"))
    p.add_argument("--site", default=None, help="veröffentlichte Seite, z. B. https://vizsim-lab.github.io/gradients2osm/")
    p.add_argument("--hauptlauf", type=int, default=None, help="Run-ID von „Steigungen rechnen“")
    p.add_argument("--dry-run", action="store_true", help="nur zeigen, welche Läufe genommen würden")
    args = p.parse_args()
    site = args.site if not args.site or args.site.endswith("/") else args.site + "/"
    datasets = collect(args.repo, args.out, site, args.hauptlauf, args.dry_run)
    if not args.dry_run:
        print(json.dumps(datasets, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
