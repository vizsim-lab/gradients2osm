"""
Erzeugt die Job-Matrix für GitHub Actions aus pipeline/regions.json.

    python3 pipeline/region_matrix.py "berlin,saarland"   # Auswahl
    python3 pipeline/region_matrix.py all                 # alle Länder

Ausgabe (für $GITHUB_OUTPUT): matrix={"include":[{"region":…,"geofabrik":…,"crs":…}, …]}
Nur Standardbibliothek, läuft auch ohne uv-Umgebung.
"""

import json
import sys
from pathlib import Path

REGIONS = json.loads((Path(__file__).parent / "regions.json").read_text(encoding="utf-8"))


def main() -> None:
    wanted = (sys.argv[1] if len(sys.argv) > 1 else "all").strip()
    names = list(REGIONS) if wanted in ("", "all") else [w.strip() for w in wanted.split(",") if w.strip()]
    unknown = [n for n in names if n not in REGIONS]
    if unknown:
        raise SystemExit(f"Unbekannte Region(en): {', '.join(unknown)}. Bekannt: {', '.join(REGIONS)}")
    include = [{"region": n, **REGIONS[n]} for n in names]
    print("matrix=" + json.dumps({"include": include}, separators=(",", ":")))


if __name__ == "__main__":
    main()
