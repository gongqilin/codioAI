from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

from common import iter_csv_files, load_config, parse_args, resolve_path, sniff_dialect, write_json


def inspect_csv(path: Path) -> dict:
    dialect = sniff_dialect(path)
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as file:
        header = next(file, "").strip()
    return {
        "path": str(path),
        "delimiter": getattr(dialect, "delimiter", ","),
        "header": header.split(getattr(dialect, "delimiter", ","))[:80],
    }


def inspect_sqlite(path: Path) -> dict:
    if not path.exists():
        return {"path": str(path), "exists": False}
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    try:
        tables = []
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
            columns = [
                {"name": col["name"], "type": col["type"]}
                for col in connection.execute(f"PRAGMA table_info({row['name']})")
            ]
            tables.append({"name": row["name"], "columns": columns})
        return {"path": str(path), "exists": True, "tables": tables}
    finally:
        connection.close()


def main() -> int:
    args = parse_args()
    config = load_config(args.config)
    mb_dir = resolve_path(config, "musicbrainz_csv_dir")
    lastfm_db = resolve_path(config, "lastfm_tags_db")
    metadata = resolve_path(config, "lastfm_tracks_metadata")

    report = {
        "musicmovearr_version": config.get("musicmovearr_version"),
        "musicmovearr_package": config.get("musicmovearr_package"),
        "musicbrainz_source_type": config.get("musicbrainz_source_type", "musicmovearr_csv"),
        "metabrainz_fullexport_url": config.get("metabrainz_fullexport_url"),
        "metabrainz_dump_archive": config.get("metabrainz_dump_archive"),
        "metabrainz_extract_dir": config.get("metabrainz_extract_dir"),
        "metabrainz_include_isrc": config.get("metabrainz_include_isrc", False),
        "lastfm_source_type": config.get("lastfm_source_type", "official_msd"),
        "musicbrainz_csv_dir": str(mb_dir),
        "musicbrainz_csv_files": [inspect_csv(path) for path in list(iter_csv_files(mb_dir))[:20]],
        "lastfm_tags_db": inspect_sqlite(lastfm_db),
        "lastfm_tracks_metadata": {
            "path": str(metadata),
            "exists": metadata.exists(),
            "hint": "Official lastfm_tags.db usually needs MSD unique_tracks.txt or raw JSON metadata for artist/title matching.",
        },
    }
    out = resolve_path(config, "output_dir") / "source_inspection.json"
    write_json(out, report)
    print(f"Wrote inspection report: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
