from __future__ import annotations

from common import connect_output_db, create_indexes, init_schema, load_config, parse_args


def main() -> int:
    args = parse_args()
    config = load_config(args.config)
    connection = connect_output_db(config)
    init_schema(connection)

    metadata_count = connection.execute("SELECT COUNT(*) AS n FROM lastfm_tracks").fetchone()["n"]
    if metadata_count == 0:
        raise RuntimeError(
            "No Last.fm artist/title metadata found. Official lastfm_tags.db alone is not enough; "
            "provide MSD unique_tracks.txt or equivalent in config.lastfm_tracks_metadata."
        )

    connection.execute("DELETE FROM track_sources WHERE source = 'lastfm_msd'")
    connection.execute("DELETE FROM track_raw_tags WHERE source = 'lastfm'")
    connection.commit()

    connection.execute(
        """
        INSERT OR IGNORE INTO track_sources (
            track_id, source, source_key, match_confidence, match_method
        )
        SELECT
            tracks.id,
            'lastfm_msd',
            lastfm_tracks.lastfm_tid,
            1.0,
            'exact_normalized_artist_title'
        FROM lastfm_tracks
        JOIN tracks
          ON tracks.title_norm = lastfm_tracks.title_norm
         AND tracks.artist_norm = lastfm_tracks.artist_norm
        """
    )
    connection.commit()

    connection.execute(
        """
        INSERT OR REPLACE INTO track_raw_tags (
            track_id, source, raw_tag, raw_tag_norm, raw_weight, normalized_weight
        )
        SELECT
            track_sources.track_id,
            'lastfm',
            lastfm_raw_tags.raw_tag,
            lastfm_raw_tags.raw_tag_norm,
            lastfm_raw_tags.raw_weight,
            CASE
              WHEN max_weights.max_weight > 0 THEN lastfm_raw_tags.raw_weight / max_weights.max_weight
              ELSE 0
            END
        FROM track_sources
        JOIN lastfm_raw_tags
          ON lastfm_raw_tags.lastfm_tid = track_sources.source_key
        JOIN (
            SELECT lastfm_tid, MAX(raw_weight) AS max_weight
            FROM lastfm_raw_tags
            GROUP BY lastfm_tid
        ) AS max_weights
          ON max_weights.lastfm_tid = lastfm_raw_tags.lastfm_tid
        WHERE track_sources.source = 'lastfm_msd'
        """
    )
    connection.commit()
    create_indexes(connection)
    matched = connection.execute("SELECT COUNT(*) AS n FROM track_sources WHERE source = 'lastfm_msd'").fetchone()["n"]
    tag_rows = connection.execute("SELECT COUNT(*) AS n FROM track_raw_tags WHERE source = 'lastfm'").fetchone()["n"]
    connection.close()
    print(f"Matching complete. matched_tracks={matched}, matched_tag_rows={tag_rows}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
