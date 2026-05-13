from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from common import ROOT, load_config, parse_args


CSV_STEPS = [
    "00_inspect_sources.py",
    "01_import_musicbrainz_csv.py",
    "02_import_lastfm_sqlite.py",
    "03_match_lastfm_to_mb.py",
    "04_apply_genre_rules.py",
    "05_export_outputs.py",
]

METABRAINZ_STEPS = [
    "00_inspect_sources.py",
    "02_import_lastfm_sqlite.py",
    "01_import_musicbrainz_csv.py",
    "03_match_lastfm_to_mb.py",
    "04_apply_genre_rules.py",
    "06_import_netease_seed.py",
    "07_tag_chinese_catalog.py",
    "05_export_outputs.py",
]


def main() -> int:
    args = parse_args()
    scripts_dir = Path(__file__).resolve().parent
    config = load_config(args.config)
    source_type = str(config.get("musicbrainz_source_type") or "musicmovearr_csv").lower()
    steps = METABRAINZ_STEPS if source_type == "metabrainz_dump" else CSV_STEPS
    for step in steps:
        print(f"\n== {step} ==")
        subprocess.run(
            [sys.executable, str(scripts_dir / step), "--config", args.config],
            cwd=ROOT,
            check=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
