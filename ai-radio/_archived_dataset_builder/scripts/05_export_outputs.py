from __future__ import annotations

import csv
import json

from common import connect_output_db, load_config, parse_args, resolve_path, write_json


def main() -> int:
    args = parse_args()
    config = load_config(args.config)
    output_dir = resolve_path(config, "output_dir")
    output_dir.mkdir(parents=True, exist_ok=True)
    export_limit = int((config.get("limits") or {}).get("exports") or 200000)
    connection = connect_output_db(config)

    tracks_path = output_dir / "tracks.csv"
    tags_path = output_dir / "track_tags.csv"
    jsonl_path = output_dir / "tracks.jsonl"

    rows = connection.execute(
        """
        SELECT id, title, artist_name, album, duration_ms, isrc
        FROM tracks
        WHERE EXISTS (SELECT 1 FROM track_genres WHERE track_genres.track_id = tracks.id)
        ORDER BY id
        LIMIT ?
        """,
        (export_limit,),
    ).fetchall()

    with tracks_path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["track_id", "title", "artist", "album", "duration_ms", "isrc"])
        for row in rows:
            writer.writerow([row["id"], row["title"], row["artist_name"], row["album"], row["duration_ms"], row["isrc"]])

    with tags_path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["track_id", "kind", "name", "parent", "score", "evidence"])
        for row in connection.execute(
            """
            SELECT track_id, genre AS name, '' AS parent, score, evidence_tags_json AS evidence
            FROM track_genres
            WHERE subgenre = ''
            UNION ALL
            SELECT track_id, subgenre AS name, genre AS parent, score, evidence_tags_json AS evidence
            FROM track_genres
            WHERE subgenre <> ''
            UNION ALL
            SELECT track_id, value AS name, facet_type AS parent, score, evidence_tags_json AS evidence
            FROM track_facets
            ORDER BY track_id, score DESC
            """
        ):
            kind = "facet" if row["parent"] in {"mood", "era", "locale", "vocal"} else ("subgenre" if row["parent"] else "genre")
            writer.writerow([row["track_id"], kind, row["name"], row["parent"], round(float(row["score"]), 4), row["evidence"]])

    with jsonl_path.open("w", encoding="utf-8") as file:
        for row in rows:
            track_id = row["id"]
            genres = [
                {"genre": item["genre"], "subgenre": item["subgenre"] or None, "score": item["score"]}
                for item in connection.execute(
                    "SELECT genre, subgenre, score FROM track_genres WHERE track_id = ? ORDER BY score DESC",
                    (track_id,),
                )
            ]
            facets = [
                {"type": item["facet_type"], "value": item["value"], "score": item["score"]}
                for item in connection.execute(
                    "SELECT facet_type, value, score FROM track_facets WHERE track_id = ? ORDER BY score DESC",
                    (track_id,),
                )
            ]
            file.write(
                json.dumps(
                    {
                        "track_id": track_id,
                        "title": row["title"],
                        "artist": row["artist_name"],
                        "album": row["album"],
                        "duration_ms": row["duration_ms"],
                        "isrc": row["isrc"],
                        "genres": genres,
                        "facets": facets,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )

    report = {
        "tracks_exported": len(rows),
        "tracks_with_genres": connection.execute("SELECT COUNT(DISTINCT track_id) AS n FROM track_genres").fetchone()["n"],
        "matched_lastfm_tracks": connection.execute("SELECT COUNT(*) AS n FROM track_sources WHERE source = 'lastfm_msd'").fetchone()["n"],
        "netease_seed_tracks": connection.execute("SELECT COUNT(*) AS n FROM track_sources WHERE source = 'netease_seed'").fetchone()["n"],
        "chinese_locale_tracks": connection.execute(
            """
            SELECT COUNT(DISTINCT track_id) AS n
            FROM track_facets
            WHERE facet_type = 'locale' AND value IN ('chinese', 'mandarin', 'cantonese')
            """
        ).fetchone()["n"],
        "english_locale_tracks": connection.execute(
            """
            SELECT COUNT(DISTINCT track_id) AS n
            FROM track_facets
            WHERE facet_type = 'locale' AND value = 'english'
            """
        ).fetchone()["n"],
        "cantonese_locale_tracks": connection.execute(
            """
            SELECT COUNT(DISTINCT track_id) AS n
            FROM track_facets
            WHERE facet_type = 'locale' AND value = 'cantonese'
            """
        ).fetchone()["n"],
        "raw_tag_rows": connection.execute("SELECT COUNT(*) AS n FROM track_raw_tags").fetchone()["n"],
        "outputs": {
            "tracks_csv": str(tracks_path),
            "track_tags_csv": str(tags_path),
            "tracks_jsonl": str(jsonl_path),
        },
    }
    write_json(output_dir / "quality_report.json", report)
    connection.close()
    print(f"Export complete. tracks={len(rows)} output={output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
