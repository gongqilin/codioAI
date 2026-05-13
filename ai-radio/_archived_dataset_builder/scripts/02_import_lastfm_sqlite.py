from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

from common import (
    batched,
    connect_output_db,
    create_indexes,
    init_schema,
    load_config,
    normalize_tag,
    normalize_text,
    parse_args,
    resolve_path,
)


def import_lastfm_metadata(connection: sqlite3.Connection, metadata_path: Path) -> int:
    if not metadata_path.exists():
        return 0
    rows: list[tuple] = []
    with metadata_path.open("r", encoding="utf-8", errors="replace", newline="") as file:
        first = file.readline()
        file.seek(0)
        if "<SEP>" in first:
            for line in file:
                parts = line.rstrip("\n").split("<SEP>")
                if len(parts) < 4:
                    continue
                tid, _song_id, artist, title = parts[:4]
                if title and artist:
                    rows.append((tid, title, normalize_text(title), artist, normalize_text(artist), metadata_path.name))
        else:
            reader = csv.DictReader(file)
            for row in reader:
                tid = row.get("tid") or row.get("track_id") or row.get("msd_track_id")
                title = row.get("title") or row.get("song_title") or row.get("track")
                artist = row.get("artist") or row.get("artist_name")
                if tid and title and artist:
                    rows.append((tid, title, normalize_text(title), artist, normalize_text(artist), metadata_path.name))
    for batch in batched(rows):
        connection.executemany(
            """
            INSERT OR REPLACE INTO lastfm_tracks (
                lastfm_tid, title, title_norm, artist_name, artist_norm, source_file
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            batch,
        )
        connection.commit()
    return len(rows)


def import_lastfm_tags(output_connection: sqlite3.Connection, lastfm_db: Path, limit: int | None) -> int:
    source = sqlite3.connect(lastfm_db)
    source.row_factory = sqlite3.Row
    try:
        query = """
            SELECT tids.tid AS tid, tags.tag AS tag, tid_tag.val AS val
            FROM tid_tag
            JOIN tids ON tid_tag.tid = tids.ROWID
            JOIN tags ON tid_tag.tag = tags.ROWID
        """
        if limit:
            query += f" LIMIT {int(limit)}"
        cursor = source.execute(query)

        def rows():
            for row in cursor:
                tag = str(row["tag"] or "").strip()
                tid = str(row["tid"] or "").strip()
                if not tid or not tag:
                    continue
                yield (tid, tag, normalize_tag(tag), float(row["val"] or 0))

        total = 0
        for batch in batched(rows()):
            output_connection.executemany(
                """
                INSERT OR REPLACE INTO lastfm_raw_tags (lastfm_tid, raw_tag, raw_tag_norm, raw_weight)
                VALUES (?, ?, ?, ?)
                """,
                batch,
            )
            output_connection.commit()
            total += len(batch)
            print(f"Imported Last.fm tag rows: {total}", end="\r")
        return total
    finally:
        source.close()


def import_renesemela_2020(output_connection: sqlite3.Connection, lastfm_db: Path, limit: int | None) -> tuple[int, int]:
    source = sqlite3.connect(lastfm_db)
    source.row_factory = sqlite3.Row
    try:
        table_names = {
            row["name"]
            for row in source.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if not {"metadata", "tags"}.issubset(table_names):
            raise RuntimeError("renesemela_2020 source must contain metadata and tags tables.")

        metadata_columns = {row["name"] for row in source.execute("PRAGMA table_info(metadata)")}
        required_metadata = {"id_dataset", "artist", "name"}
        if not required_metadata.issubset(metadata_columns):
            raise RuntimeError(f"metadata table missing required columns: {sorted(required_metadata - metadata_columns)}")

        tag_columns = [
            row["name"]
            for row in source.execute("PRAGMA table_info(tags)")
            if row["name"] != "id_dataset"
        ]
        if not tag_columns:
            raise RuntimeError("tags table has no tag columns.")

        metadata_query = "SELECT id_dataset, artist, name FROM metadata"
        if limit:
            metadata_query += f" LIMIT {int(limit)}"
        metadata_rows = []
        allowed_ids: set[str] = set()
        for row in source.execute(metadata_query):
            dataset_id = str(row["id_dataset"] or "").strip()
            artist = str(row["artist"] or "").strip()
            title = str(row["name"] or "").strip()
            if not dataset_id or not artist or not title:
                continue
            allowed_ids.add(dataset_id)
            metadata_rows.append((dataset_id, title, normalize_text(title), artist, normalize_text(artist), "renesemela_2020"))
        for batch in batched(metadata_rows):
            output_connection.executemany(
                """
                INSERT OR REPLACE INTO lastfm_tracks (
                    lastfm_tid, title, title_norm, artist_name, artist_norm, source_file
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                batch,
            )
            output_connection.commit()

        quoted_tags = ", ".join(f'"{column}"' for column in tag_columns)
        tag_query = f'SELECT id_dataset, {quoted_tags} FROM tags'
        if limit:
            tag_query += f" LIMIT {int(limit)}"
        total_tags = 0

        def rows():
            for row in source.execute(tag_query):
                dataset_id = str(row["id_dataset"] or "").strip()
                if not dataset_id or (allowed_ids and dataset_id not in allowed_ids):
                    continue
                for column in tag_columns:
                    try:
                        value = float(row[column] or 0)
                    except (TypeError, ValueError):
                        value = 0.0
                    if value <= 0:
                        continue
                    tag = column.replace("_", " ")
                    yield (dataset_id, tag, normalize_tag(tag), value)

        for batch in batched(rows()):
            output_connection.executemany(
                """
                INSERT OR REPLACE INTO lastfm_raw_tags (lastfm_tid, raw_tag, raw_tag_norm, raw_weight)
                VALUES (?, ?, ?, ?)
                """,
                batch,
            )
            output_connection.commit()
            total_tags += len(batch)
            print(f"Imported Last.fm 2020 tag rows: {total_tags}", end="\r")
        return len(metadata_rows), total_tags
    finally:
        source.close()


def main() -> int:
    args = parse_args()
    config = load_config(args.config)
    connection = connect_output_db(config)
    init_schema(connection)
    lastfm_db = resolve_path(config, "lastfm_tags_db")
    metadata_path = resolve_path(config, "lastfm_tracks_metadata")
    if not lastfm_db.exists():
        raise FileNotFoundError(f"Last.fm SQLite not found: {lastfm_db}")
    source_type = str(config.get("lastfm_source_type") or "official_msd").lower()
    tag_limit = (config.get("limits") or {}).get("lastfm_tag_rows")
    if source_type == "renesemela_2020":
        metadata_count, tag_count = import_renesemela_2020(connection, lastfm_db, tag_limit)
    elif source_type == "official_msd":
        metadata_count = import_lastfm_metadata(connection, metadata_path)
        tag_count = import_lastfm_tags(connection, lastfm_db, tag_limit)
    else:
        raise ValueError("lastfm_source_type must be 'renesemela_2020' or 'official_msd'.")
    create_indexes(connection)
    connection.close()
    print(f"\nLast.fm import complete. source_type={source_type}, metadata={metadata_count}, tags={tag_count}")
    if metadata_count == 0:
        print("WARNING: no Last.fm track metadata imported. Matching cannot run safely without artist/title metadata.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
