from __future__ import annotations

import json
import re
from typing import Any

from common import connect_output_db, create_indexes, init_schema, load_config, normalize_tag, normalize_text, parse_args


RULE_VERSION = "netease-chinese-seed-2026-05-05"
GENRE_ALIASES = {
    "mandopop": ("pop", "mandopop"),
    "chinese pop": ("pop", "mandopop"),
    "pop": ("pop", ""),
    "chinese folk": ("folk", "chinese folk"),
    "folk": ("folk", ""),
    "c-rap": ("hip hop", "c-rap"),
    "hip hop": ("hip hop", ""),
    "chinese r&b": ("r&b", "chinese r&b"),
    "r&b": ("r&b", ""),
    "electronic": ("electronic", ""),
    "edm": ("electronic", "edm"),
    "cantonese pop": ("pop", "cantonese pop"),
    "guofeng": ("pop", "guofeng"),
    "gufeng": ("pop", "gufeng"),
    "chinese rock": ("rock", "chinese rock"),
    "rock": ("rock", ""),
    "chinese indie": ("pop", "chinese indie"),
    "indie": ("pop", "indie pop"),
    "soundtrack": ("soundtrack", ""),
    "ost": ("soundtrack", "ost"),
}
FACET_ALIASES = {
    "chinese": ("locale", "chinese"),
    "english": ("locale", "english"),
    "mandarin": ("locale", "mandarin"),
    "cantonese": ("locale", "cantonese"),
    "sad": ("mood", "sad"),
    "calm": ("mood", "calm"),
    "romantic": ("mood", "romantic"),
    "energetic": ("mood", "energetic"),
    "dark": ("mood", "dark"),
    "dreamy": ("mood", "dreamy"),
    "acoustic": ("vocal", "acoustic"),
}
QUERY_HINTS = [
    ("伤感", ("mood", "sad")),
    ("情歌", ("mood", "romantic")),
    ("民谣", ("vocal", "acoustic")),
    ("粤语", ("locale", "cantonese")),
    ("国风", ("mood", "dreamy")),
    ("古风", ("mood", "dreamy")),
    ("摇滚", ("mood", "energetic")),
]
VARIANT_PATTERN = re.compile(
    r"(伴奏|翻唱|cover|remix|dj|live|片段|铃声|剪辑|纯音乐|伴奏版|type beat|免费可商用|女声版|男声版|新编版|重唱版|重制版|新版|民国版)",
    re.IGNORECASE,
)


def load_json_list(value: Any) -> list[str]:
    if not value:
        return []
    try:
        data = json.loads(str(value))
    except json.JSONDecodeError:
        return []
    return [str(item) for item in data if str(item).strip()] if isinstance(data, list) else []


def evidence(tag: str, source: str, weight: float = 1.0) -> str:
    return json.dumps([{"tag": tag, "source": source, "weight": weight}], ensure_ascii=False)


def is_variant(row) -> bool:
    blob = f"{row['title']} {row['artist_name']} {row['album'] or ''}"
    return bool(VARIANT_PATTERN.search(blob))


def genre_candidates(tags: list[str]) -> list[tuple[str, str, str]]:
    candidates: list[tuple[str, str, str]] = []
    for tag in tags:
        key = normalize_tag(tag)
        mapped = GENRE_ALIASES.get(key)
        if mapped:
            candidates.append((mapped[0], mapped[1], tag))
    return candidates


def facet_candidates(tags: list[str], source_label: str) -> list[tuple[str, str, str]]:
    candidates: list[tuple[str, str, str]] = []
    for tag in tags:
        key = normalize_tag(tag)
        mapped = FACET_ALIASES.get(key)
        if mapped:
            candidates.append((mapped[0], mapped[1], tag))
    for needle, mapped in QUERY_HINTS:
        if needle in source_label:
            candidates.append((mapped[0], mapped[1], source_label))
    return candidates


def clear_existing_netease_catalog(connection) -> None:
    rows = connection.execute(
        """
        SELECT track_id
        FROM track_sources
        WHERE source = 'netease_seed'
        """
    ).fetchall()
    ids = [str(row["track_id"]) for row in rows]
    if not ids:
        return
    placeholders = ",".join("?" for _ in ids)
    for table in ("track_facets", "track_genres", "track_raw_tags", "track_sources"):
        connection.execute(f"DELETE FROM {table} WHERE track_id IN ({placeholders})", ids)
    connection.execute(f"DELETE FROM tracks WHERE id IN ({placeholders})", ids)
    connection.commit()


def main() -> int:
    args = parse_args()
    config = load_config(args.config)
    connection = connect_output_db(config)
    init_schema(connection)
    clear_existing_netease_catalog(connection)

    rows = connection.execute(
        """
        SELECT source_id, title, title_norm, artist_name, artist_norm, album, duration_ms,
               playable, source_label, raw_tags_json
        FROM netease_seed_tracks
        WHERE playable = 1
        ORDER BY source_id
        """
    ).fetchall()

    inserted = 0
    skipped_variant = 0
    for row in rows:
        if is_variant(row):
            skipped_variant += 1
            continue
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO tracks (
                mb_recording_id, title, title_norm, artist_name, artist_norm, album,
                duration_ms, isrc, source_file, source_quality
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
            """,
            (
                f"netease:{row['source_id']}",
                row["title"],
                row["title_norm"] or normalize_text(row["title"]),
                row["artist_name"],
                row["artist_norm"] or normalize_text(row["artist_name"]),
                row["album"],
                row["duration_ms"],
                row["source_label"],
                "netease_seed",
            ),
        )
        track = connection.execute(
            "SELECT id FROM tracks WHERE mb_recording_id = ?",
            (f"netease:{row['source_id']}",),
        ).fetchone()
        if not track:
            continue
        track_id = int(track["id"])
        connection.execute(
            """
            INSERT OR REPLACE INTO track_sources (
                track_id, source, source_key, match_confidence, match_method
            )
            VALUES (?, 'netease_seed', ?, 1.0, 'netease_source_id')
            """,
            (track_id, str(row["source_id"])),
        )

        raw_tags = load_json_list(row["raw_tags_json"])
        for raw_tag in raw_tags:
            connection.execute(
                """
                INSERT OR REPLACE INTO track_raw_tags (
                    track_id, source, raw_tag, raw_tag_norm, raw_weight, normalized_weight
                )
                VALUES (?, 'netease_seed', ?, ?, 1.0, 1.0)
                """,
                (track_id, raw_tag, normalize_tag(raw_tag)),
            )

        genres = genre_candidates(raw_tags)
        if not genres:
            genres = [("pop", "mandopop", "default_chinese_seed")]
        seen_genres: set[tuple[str, str]] = set()
        for genre, subgenre, tag in genres[:4]:
            key = (genre, subgenre)
            if key in seen_genres:
                continue
            seen_genres.add(key)
            connection.execute(
                """
                INSERT OR REPLACE INTO track_genres (
                    track_id, genre, subgenre, score, evidence_tags_json, rule_version
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (track_id, genre, subgenre, 1.0, evidence(tag, "netease_seed"), RULE_VERSION),
            )

        facets = facet_candidates(raw_tags, row["source_label"])
        if not any(facet_type == "locale" for facet_type, _value, _tag in facets):
            facets.append(("locale", "chinese", "default_chinese_seed"))
        seen_facets: set[tuple[str, str]] = set()
        for facet_type, value, tag in facets[:6]:
            key = (facet_type, value)
            if key in seen_facets:
                continue
            seen_facets.add(key)
            connection.execute(
                """
                INSERT OR REPLACE INTO track_facets (
                    track_id, facet_type, value, score, evidence_tags_json, rule_version
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (track_id, facet_type, value, 1.0, evidence(tag, "netease_seed"), RULE_VERSION),
            )
        inserted += 1

    connection.commit()
    create_indexes(connection)
    seed_tracks = connection.execute("SELECT COUNT(*) AS n FROM track_sources WHERE source = 'netease_seed'").fetchone()["n"]
    connection.close()
    print(f"Netease catalog tagging complete. inserted={inserted} netease_seed_tracks={seed_tracks} skipped_variant={skipped_variant}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
