from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterable


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = ROOT / "dataset_builder" / "configs" / "source_paths.example.json"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="Path to source_paths JSON config.")
    return parser.parse_args()


def load_config(path: str | Path) -> dict[str, Any]:
    config_path = Path(path)
    if not config_path.is_absolute():
        config_path = ROOT / config_path
    with config_path.open("r", encoding="utf-8-sig") as file:
        config = json.load(file)
    for key in ("work_dir", "temp_dir", "output_dir"):
        Path(config[key]).mkdir(parents=True, exist_ok=True)
    return config


def resolve_path(config: dict[str, Any], key: str) -> Path:
    path = Path(config[key])
    return path if path.is_absolute() else ROOT / path


def optional_path(config: dict[str, Any], key: str) -> Path | None:
    value = config.get(key)
    if not value:
        return None
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


def connect_output_db(config: dict[str, Any]) -> sqlite3.Connection:
    db_path = resolve_path(config, "output_db")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = NORMAL")
    connection.execute("PRAGMA temp_store = MEMORY")
    return connection


def init_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS tracks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mb_recording_id TEXT,
            title TEXT NOT NULL,
            title_norm TEXT NOT NULL,
            artist_name TEXT NOT NULL,
            artist_norm TEXT NOT NULL,
            album TEXT,
            duration_ms INTEGER,
            isrc TEXT,
            source_file TEXT,
            source_quality TEXT DEFAULT 'musicbrainz_csv'
        );

        CREATE TABLE IF NOT EXISTS lastfm_tracks (
            lastfm_tid TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            title_norm TEXT NOT NULL,
            artist_name TEXT NOT NULL,
            artist_norm TEXT NOT NULL,
            source_file TEXT
        );

        CREATE TABLE IF NOT EXISTS lastfm_raw_tags (
            lastfm_tid TEXT NOT NULL,
            raw_tag TEXT NOT NULL,
            raw_tag_norm TEXT NOT NULL,
            raw_weight REAL NOT NULL,
            PRIMARY KEY (lastfm_tid, raw_tag_norm)
        );

        CREATE TABLE IF NOT EXISTS track_sources (
            track_id INTEGER NOT NULL,
            source TEXT NOT NULL,
            source_key TEXT NOT NULL,
            match_confidence REAL NOT NULL,
            match_method TEXT NOT NULL,
            PRIMARY KEY (track_id, source, source_key),
            FOREIGN KEY (track_id) REFERENCES tracks(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS track_raw_tags (
            track_id INTEGER NOT NULL,
            source TEXT NOT NULL,
            raw_tag TEXT NOT NULL,
            raw_tag_norm TEXT NOT NULL,
            raw_weight REAL NOT NULL,
            normalized_weight REAL NOT NULL,
            PRIMARY KEY (track_id, source, raw_tag_norm),
            FOREIGN KEY (track_id) REFERENCES tracks(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS track_genres (
            track_id INTEGER NOT NULL,
            genre TEXT NOT NULL,
            subgenre TEXT NOT NULL DEFAULT '',
            score REAL NOT NULL,
            evidence_tags_json TEXT NOT NULL,
            rule_version TEXT NOT NULL,
            PRIMARY KEY (track_id, genre, subgenre),
            FOREIGN KEY (track_id) REFERENCES tracks(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS track_facets (
            track_id INTEGER NOT NULL,
            facet_type TEXT NOT NULL,
            value TEXT NOT NULL,
            score REAL NOT NULL,
            evidence_tags_json TEXT NOT NULL,
            rule_version TEXT NOT NULL,
            PRIMARY KEY (track_id, facet_type, value),
            FOREIGN KEY (track_id) REFERENCES tracks(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS netease_seed_tracks (
            source_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            title_norm TEXT NOT NULL,
            artist_name TEXT NOT NULL,
            artist_norm TEXT NOT NULL,
            album TEXT,
            duration_ms INTEGER,
            cover_url TEXT,
            playable INTEGER NOT NULL DEFAULT 0,
            playable_reason TEXT,
            url_code INTEGER,
            trial_seconds REAL,
            source_label TEXT NOT NULL,
            raw_tags_json TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    connection.commit()


def create_indexes(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_tracks_norm ON tracks(title_norm, artist_norm);
        CREATE INDEX IF NOT EXISTS idx_tracks_isrc ON tracks(isrc);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_tracks_mbid
            ON tracks(mb_recording_id)
            WHERE mb_recording_id IS NOT NULL;
        CREATE UNIQUE INDEX IF NOT EXISTS idx_tracks_identity
            ON tracks(title_norm, artist_norm, COALESCE(duration_ms, -1), COALESCE(isrc, ''));
        CREATE INDEX IF NOT EXISTS idx_lastfm_tracks_norm ON lastfm_tracks(title_norm, artist_norm);
        CREATE INDEX IF NOT EXISTS idx_lastfm_raw_tags_tid ON lastfm_raw_tags(lastfm_tid);
        CREATE INDEX IF NOT EXISTS idx_track_raw_tags_track ON track_raw_tags(track_id);
        CREATE INDEX IF NOT EXISTS idx_track_genres_track ON track_genres(track_id);
        CREATE INDEX IF NOT EXISTS idx_track_facets_track ON track_facets(track_id);
        CREATE INDEX IF NOT EXISTS idx_netease_seed_norm ON netease_seed_tracks(title_norm, artist_norm);
        """
    )
    connection.commit()


def normalize_text(value: Any) -> str:
    text = str(value or "").lower()
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", "", text)
    text = re.sub(r"\b(remaster(ed)?|deluxe|explicit|clean|radio edit|single version)\b", "", text)
    return "".join(char for char in text if char.isalnum() or "\u4e00" <= char <= "\u9fff")


def normalize_tag(value: Any) -> str:
    text = str(value or "").lower().strip()
    text = text.replace("_", " ").replace("-", " ")
    text = re.sub(r"\s+", " ", text)
    return text


def parse_duration_ms(value: Any) -> int | None:
    if value is None or value == "":
        return None
    text = str(value).strip()
    try:
        number = float(text)
        if number <= 0:
            return None
        return int(number if number > 1000 else number * 1000)
    except ValueError:
        pass
    match = re.match(r"(?:(\d+):)?(\d+):(\d+)(?:\.(\d+))?$", text)
    if not match:
        return None
    hours, minutes, seconds, millis = match.groups()
    total = int(seconds) + int(minutes) * 60 + (int(hours) * 3600 if hours else 0)
    return total * 1000 + int((millis or "0").ljust(3, "0")[:3])


def iter_csv_files(directory: Path) -> Iterable[Path]:
    if not directory.exists():
        return []
    return sorted([*directory.glob("*.csv"), *directory.glob("*.tsv"), *directory.glob("*.txt")])


def sniff_dialect(path: Path) -> csv.Dialect:
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as file:
        sample = file.read(8192)
    try:
        return csv.Sniffer().sniff(sample, delimiters=",\t;|")
    except csv.Error:
        return csv.excel


def pick(row: dict[str, Any], candidates: list[str]) -> Any:
    lower_map = {key.lower(): key for key in row.keys()}
    for candidate in candidates:
        key = lower_map.get(candidate.lower())
        if key is not None and row.get(key) not in (None, ""):
            return row.get(key)
    return None


def batched(items: Iterable[tuple], size: int = 5000) -> Iterable[list[tuple]]:
    batch: list[tuple] = []
    for item in items:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        json.dump(value, file, ensure_ascii=False, indent=2)
