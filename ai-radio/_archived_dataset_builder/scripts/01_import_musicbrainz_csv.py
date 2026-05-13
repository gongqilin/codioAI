from __future__ import annotations

import csv
import io
import tarfile
import time
import urllib.request
from pathlib import Path

from common import (
    batched,
    connect_output_db,
    create_indexes,
    init_schema,
    iter_csv_files,
    load_config,
    normalize_text,
    optional_path,
    parse_args,
    parse_duration_ms,
    pick,
    resolve_path,
    sniff_dialect,
)


TITLE_COLUMNS = ["TrackTitle", "RecordingTitle", "RecordingName", "TrackName", "Title", "Name"]
ARTIST_COLUMNS = ["ArtistName", "TrackArtistName", "RecordingArtist", "Artist", "CreditName"]
ALBUM_COLUMNS = ["AlbumName", "ReleaseTitle", "ReleaseName", "Album", "ReleaseGroupName"]
DURATION_COLUMNS = ["TrackDuration", "RecordingLength", "DurationMs", "Duration", "Length", "TrackLength"]
ISRC_COLUMNS = ["TrackISRC", "ISRC", "RecordingISRC"]
MBID_COLUMNS = ["RecordingMBID", "RecordingId", "MusicBrainzRecordingId", "TrackMBID", "MBID", "GID"]
METABRAINZ_MEMBER_NAMES = {
    "recording": "mbdump/recording",
    "artist_credit_name": "mbdump/artist_credit_name",
    "isrc": "mbdump/isrc",
}
METABRAINZ_REQUIRED_TABLES = ("recording", "artist_credit_name")


def rows_from_musicbrainz_csv(path: Path, limit: int | None):
    dialect = sniff_dialect(path)
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as file:
        reader = csv.DictReader(file, dialect=dialect)
        for index, row in enumerate(reader):
            if limit is not None and index >= limit:
                break
            title = pick(row, TITLE_COLUMNS)
            artist = pick(row, ARTIST_COLUMNS)
            if not title or not artist:
                continue
            title_norm = normalize_text(title)
            artist_norm = normalize_text(artist)
            if not title_norm or not artist_norm:
                continue
            yield (
                str(pick(row, MBID_COLUMNS) or "") or None,
                str(title).strip(),
                title_norm,
                str(artist).strip(),
                artist_norm,
                str(pick(row, ALBUM_COLUMNS) or "").strip() or None,
                parse_duration_ms(pick(row, DURATION_COLUMNS)),
                str(pick(row, ISRC_COLUMNS) or "").strip() or None,
                path.name,
            )


def main() -> int:
    args = parse_args()
    config = load_config(args.config)
    source_type = str(config.get("musicbrainz_source_type") or "musicmovearr_csv").lower()
    if source_type == "metabrainz_dump":
        return import_metabrainz_dump(config)
    if source_type != "musicmovearr_csv":
        raise ValueError("musicbrainz_source_type must be 'musicmovearr_csv' or 'metabrainz_dump'.")
    return import_musicmovearr_csv(config)


def import_musicmovearr_csv(config: dict) -> int:
    connection = connect_output_db(config)
    init_schema(connection)
    mb_dir = resolve_path(config, "musicbrainz_csv_dir")
    row_limit = (config.get("limits") or {}).get("musicbrainz_rows")

    total = 0
    insert_sql = """
        INSERT OR IGNORE INTO tracks (
            mb_recording_id, title, title_norm, artist_name, artist_norm, album, duration_ms, isrc, source_file
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    for path in iter_csv_files(mb_dir):
        lower_name = path.name.lower()
        if "track" not in lower_name and "recording" not in lower_name and len(list(iter_csv_files(mb_dir))) > 1:
            continue
        remaining = None if row_limit is None else max(0, int(row_limit) - total)
        if remaining == 0:
            break
        for batch in batched(rows_from_musicbrainz_csv(path, remaining)):
            connection.executemany(insert_sql, batch)
            connection.commit()
            total += len(batch)
            print(f"Imported MusicBrainz rows: {total}", end="\r")
            if row_limit is not None and total >= int(row_limit):
                break
    create_indexes(connection)
    count = connection.execute("SELECT COUNT(*) AS n FROM tracks").fetchone()["n"]
    connection.close()
    print(f"\nMusicBrainz import complete. tracks={count}")
    return 0


def download_metabrainz_dump(config: dict) -> Path:
    archive = optional_path(config, "metabrainz_dump_archive")
    if archive is None:
        archive = resolve_path(config, "output_dir").parent / "source" / "metabrainz" / "mbdump.tar.bz2"
    archive.parent.mkdir(parents=True, exist_ok=True)
    if archive.exists() and archive.stat().st_size > 0:
        return archive
    url = str(config.get("metabrainz_fullexport_url") or "").strip()
    if not url:
        raise ValueError("metabrainz_fullexport_url is required when metabrainz_dump_archive is missing.")
    tmp_path = archive.with_suffix(archive.suffix + ".part")
    print(f"Downloading MetaBrainz dump: {url}")
    with urllib.request.urlopen(url) as response, tmp_path.open("wb") as file:
        total = int(response.headers.get("Content-Length") or 0)
        downloaded = 0
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            file.write(chunk)
            downloaded += len(chunk)
            if total:
                print(f"Downloaded {downloaded / total:.1%}", end="\r")
            else:
                print(f"Downloaded {downloaded // (1024 * 1024)} MiB", end="\r")
    tmp_path.replace(archive)
    print(f"\nDownloaded MetaBrainz dump: {archive}")
    return archive


def iter_mbdump_rows(tar: tarfile.TarFile, member_name: str):
    member = tar.getmember(member_name)
    raw = tar.extractfile(member)
    if raw is None:
        return
    with raw, io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline="") as file:
        for line in file:
            yield [None if item == r"\N" else item for item in line.rstrip("\n").split("\t")]


def metabrainz_extract_dir(config: dict) -> Path:
    configured = optional_path(config, "metabrainz_extract_dir")
    if configured is not None:
        return configured
    return resolve_path(config, "temp_dir") / "metabrainz_extract"


def extracted_table_path(config: dict, table_key: str) -> Path:
    return metabrainz_extract_dir(config) / METABRAINZ_MEMBER_NAMES[table_key]


def include_metabrainz_isrc(config: dict) -> bool:
    return bool(config.get("metabrainz_include_isrc", False))


def ensure_metabrainz_tables(config: dict, archive: Path) -> dict[str, Path]:
    table_keys = [*METABRAINZ_REQUIRED_TABLES]
    if include_metabrainz_isrc(config):
        table_keys.append("isrc")

    paths = {key: extracted_table_path(config, key) for key in table_keys}
    missing = [key for key, path in paths.items() if not path.exists() or path.stat().st_size == 0]
    if not missing:
        print(f"Using extracted MetaBrainz tables: {metabrainz_extract_dir(config)}")
        return paths

    extract_root = metabrainz_extract_dir(config)
    extract_root.mkdir(parents=True, exist_ok=True)
    wanted_members = {METABRAINZ_MEMBER_NAMES[key]: key for key in missing}
    found: set[str] = set()
    started = time.monotonic()
    print(f"Extracting MetaBrainz tables to {extract_root}...")
    with tarfile.open(archive, "r|bz2") as tar:
        for member in tar:
            key = wanted_members.get(member.name)
            if key is None:
                continue
            target = paths[key]
            target.parent.mkdir(parents=True, exist_ok=True)
            raw = tar.extractfile(member)
            if raw is None:
                continue
            tmp_path = target.with_suffix(target.suffix + ".part")
            written = 0
            with raw, tmp_path.open("wb") as file:
                while True:
                    chunk = raw.read(1024 * 1024 * 8)
                    if not chunk:
                        break
                    file.write(chunk)
                    written += len(chunk)
                    if written and written % (1024 * 1024 * 256) < len(chunk):
                        print(f"Extracting {member.name}: {written // (1024 * 1024)} MiB", end="\r")
            tmp_path.replace(target)
            found.add(key)
            elapsed = time.monotonic() - started
            print(f"\nExtracted {member.name} -> {target} ({target.stat().st_size // (1024 * 1024)} MiB, {elapsed:.1f}s)")
            if found == set(missing):
                break

    not_found = set(missing) - found
    if not_found:
        missing_names = ", ".join(METABRAINZ_MEMBER_NAMES[key] for key in sorted(not_found))
        raise FileNotFoundError(f"Missing MetaBrainz table(s) in dump: {missing_names}")
    return paths


def iter_tsv_rows(path: Path):
    with path.open("r", encoding="utf-8", errors="replace", newline="") as file:
        for line in file:
            yield [None if item == r"\N" else item for item in line.rstrip("\n").split("\t")]


def artist_credit_names(parts_by_credit: dict[int, list[tuple[int, str, str]]]) -> dict[int, str]:
    names: dict[int, str] = {}
    for credit_id, parts in parts_by_credit.items():
        ordered = sorted(parts, key=lambda item: item[0])
        names[credit_id] = "".join(f"{name}{join_phrase or ''}" for _pos, name, join_phrase in ordered).strip()
    return names


def clear_metabrainz_tracks(connection) -> None:
    where_clause = "track_id IN (SELECT id FROM tracks WHERE source_quality = 'metabrainz_dump')"
    for table in ("track_facets", "track_genres", "track_raw_tags", "track_sources"):
        connection.execute(f"DELETE FROM {table} WHERE {where_clause}")
    connection.execute("DELETE FROM tracks WHERE source_quality = 'metabrainz_dump'")
    connection.commit()


def import_metabrainz_dump(config: dict) -> int:
    connection = connect_output_db(config)
    init_schema(connection)
    clear_metabrainz_tracks(connection)
    target_rows = connection.execute(
        """
        SELECT lastfm_tid, title_norm, artist_norm
        FROM lastfm_tracks
        WHERE title_norm <> '' AND artist_norm <> ''
        """
    ).fetchall()
    if not target_rows:
        raise RuntimeError("Import Last.fm first before MetaBrainz matching; lastfm_tracks is empty.")
    target_title_norms = {row["title_norm"] for row in target_rows}
    target_pairs = {(row["title_norm"], row["artist_norm"]) for row in target_rows}
    archive = download_metabrainz_dump(config)
    table_paths = ensure_metabrainz_tables(config, archive)
    row_limit = (config.get("limits") or {}).get("musicbrainz_rows")
    max_recording_scan = int(row_limit) if row_limit else None

    candidates: list[dict] = []
    candidate_credit_ids: set[int] = set()
    print("Scanning MetaBrainz recording table...")
    started = time.monotonic()
    scanned = 0
    for parts in iter_tsv_rows(table_paths["recording"]):
        scanned += 1
        if max_recording_scan and scanned > max_recording_scan:
            break
        if len(parts) < 5:
            continue
        recording_id = int(parts[0])
        gid = parts[1]
        title = parts[2] or ""
        title_norm = normalize_text(title)
        if title_norm not in target_title_norms:
            if scanned % 100000 == 0:
                elapsed = max(0.1, time.monotonic() - started)
                print(f"Recording rows scanned={scanned:,} candidates={len(candidates):,} speed={scanned / elapsed:,.0f}/s", end="\r")
            continue
        try:
            artist_credit_id = int(parts[3])
        except (TypeError, ValueError):
            continue
        candidates.append({
            "recording_id": recording_id,
            "mbid": gid,
            "title": title,
            "title_norm": title_norm,
            "artist_credit_id": artist_credit_id,
            "duration_ms": parse_duration_ms(parts[4]),
        })
        candidate_credit_ids.add(artist_credit_id)
        if scanned % 100000 == 0 or len(candidates) % 5000 == 0:
            elapsed = max(0.1, time.monotonic() - started)
            print(f"Recording rows scanned={scanned:,} candidates={len(candidates):,} speed={scanned / elapsed:,.0f}/s", end="\r")
    print(f"\nCandidate recordings: {len(candidates):,} from scanned rows={scanned:,}")

    if not candidates:
        connection.close()
        print("MetaBrainz import complete. No candidate recordings found.")
        return 0

    parts_by_credit: dict[int, list[tuple[int, str, str]]] = {}
    print("Scanning MetaBrainz artist_credit_name table...")
    started = time.monotonic()
    scanned = 0
    for parts in iter_tsv_rows(table_paths["artist_credit_name"]):
        scanned += 1
        if len(parts) < 5:
            continue
        try:
            credit_id = int(parts[0])
        except (TypeError, ValueError):
            continue
        if credit_id not in candidate_credit_ids:
            if scanned % 100000 == 0:
                elapsed = max(0.1, time.monotonic() - started)
                print(f"Artist credit rows scanned={scanned:,} matched_credits={len(parts_by_credit):,} speed={scanned / elapsed:,.0f}/s", end="\r")
            continue
        try:
            position = int(parts[1])
        except (TypeError, ValueError):
            position = 0
        parts_by_credit.setdefault(credit_id, []).append((position, parts[3] or "", parts[4] or ""))
        if scanned % 100000 == 0:
            elapsed = max(0.1, time.monotonic() - started)
            print(f"Artist credit rows scanned={scanned:,} matched_credits={len(parts_by_credit):,} speed={scanned / elapsed:,.0f}/s", end="\r")
    print(f"\nArtist credits matched: {len(parts_by_credit):,} from scanned rows={scanned:,}")
    credit_names = artist_credit_names(parts_by_credit)

    matched_recording_ids: set[int] = set()
    rows_to_insert: list[tuple] = []
    accepted_recording_ids: list[int] = []
    seen_identity: set[tuple[str, str, int | None]] = set()
    for candidate in candidates:
        artist = credit_names.get(candidate["artist_credit_id"])
        if not artist:
            continue
        artist_norm = normalize_text(artist)
        if (candidate["title_norm"], artist_norm) not in target_pairs:
            continue
        identity = (candidate["title_norm"], artist_norm, candidate["duration_ms"])
        if identity in seen_identity:
            continue
        seen_identity.add(identity)
        matched_recording_ids.add(candidate["recording_id"])
        accepted_recording_ids.append(candidate["recording_id"])
        rows_to_insert.append((
            candidate["mbid"],
            candidate["title"],
            candidate["title_norm"],
            artist,
            artist_norm,
            None,
            candidate["duration_ms"],
            None,
            archive.name,
            "metabrainz_dump",
        ))

    isrc_by_recording: dict[int, str] = {}
    if matched_recording_ids and include_metabrainz_isrc(config):
        print("Scanning MetaBrainz ISRC table...")
        started = time.monotonic()
        scanned = 0
        for parts in iter_tsv_rows(table_paths["isrc"]):
            scanned += 1
            if len(parts) < 3:
                continue
            try:
                recording_id = int(parts[1])
            except (TypeError, ValueError):
                continue
            if recording_id in matched_recording_ids and recording_id not in isrc_by_recording:
                isrc_by_recording[recording_id] = parts[2] or ""
            if scanned % 100000 == 0:
                elapsed = max(0.1, time.monotonic() - started)
                print(f"ISRC rows scanned={scanned:,} matched_isrc={len(isrc_by_recording):,} speed={scanned / elapsed:,.0f}/s", end="\r")
        print(f"\nISRC matched: {len(isrc_by_recording):,} from scanned rows={scanned:,}")
    elif matched_recording_ids:
        print("Skipping MetaBrainz ISRC table. Set metabrainz_include_isrc=true to import it.")

    rows_with_isrc: list[tuple] = []
    for row_tuple, recording_id in zip(rows_to_insert, accepted_recording_ids, strict=False):
        row = list(row_tuple)
        row[7] = isrc_by_recording.get(recording_id) or None
        rows_with_isrc.append(tuple(row))

    connection.executemany(
        """
        INSERT OR IGNORE INTO tracks (
            mb_recording_id, title, title_norm, artist_name, artist_norm, album,
            duration_ms, isrc, source_file, source_quality
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows_with_isrc,
    )
    connection.commit()
    create_indexes(connection)
    count = connection.execute("SELECT COUNT(*) AS n FROM tracks").fetchone()["n"]
    connection.close()
    print(f"MetaBrainz import complete. inserted_candidates={len(rows_with_isrc)}, tracks={count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
