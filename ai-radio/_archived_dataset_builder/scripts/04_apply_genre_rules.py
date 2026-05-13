from __future__ import annotations

import json
from collections import defaultdict

from common import connect_output_db, create_indexes, init_schema, load_config, normalize_tag, parse_args, resolve_path


def load_rules(config: dict) -> dict:
    path = resolve_path(config, "genre_rules")
    with path.open("r", encoding="utf-8") as file:
        return json.load(file)


def build_maps(rules: dict) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, str]], set[str], dict[str, str]]:
    aliases = {normalize_tag(key): normalize_tag(value) for key, value in (rules.get("aliases") or {}).items()}
    ignored = {normalize_tag(key) for key in (rules.get("ignore") or {}).keys()}
    genre_map: dict[str, tuple[str, str]] = {}
    facet_map: dict[str, tuple[str, str]] = {}

    for genre, info in (rules.get("genres") or {}).items():
        genre_norm = normalize_tag(genre)
        genre_map[genre_norm] = (genre, "")
        for alias in info.get("aliases") or []:
            genre_map[normalize_tag(alias)] = (genre, "")
        for subgenre, aliases_for_subgenre in (info.get("children") or {}).items():
            subgenre_norm = normalize_tag(subgenre)
            genre_map[subgenre_norm] = (genre, subgenre)
            for alias in aliases_for_subgenre or []:
                genre_map[normalize_tag(alias)] = (genre, subgenre)

    for facet_type, values in (rules.get("facets") or {}).items():
        for value, aliases_for_value in values.items():
            facet_map[normalize_tag(value)] = (facet_type, value)
            for alias in aliases_for_value or []:
                facet_map[normalize_tag(alias)] = (facet_type, value)
    return genre_map, facet_map, ignored, aliases


def canonical_tag(raw_tag_norm: str, aliases: dict[str, str]) -> str:
    return aliases.get(raw_tag_norm, raw_tag_norm)


def main() -> int:
    args = parse_args()
    config = load_config(args.config)
    rules = load_rules(config)
    policy = rules.get("policy") or {}
    min_weight = float(policy.get("min_normalized_tag_weight", 0.28))
    max_genres = int(policy.get("max_genres_per_track", 2))
    max_subgenres = int(policy.get("max_subgenres_per_track", 4))
    max_facets = int(policy.get("max_facets_per_track", 6))
    genre_map, facet_map, ignored, aliases = build_maps(rules)

    connection = connect_output_db(config)
    init_schema(connection)
    connection.execute("DELETE FROM track_genres")
    connection.execute("DELETE FROM track_facets")
    connection.commit()

    current_track_id = None
    genre_scores: dict[tuple[str, str], dict] = {}
    facet_scores: dict[tuple[str, str], dict] = {}
    inserted_genres = 0
    inserted_facets = 0

    def flush() -> None:
        nonlocal inserted_genres, inserted_facets, genre_scores, facet_scores, current_track_id
        if current_track_id is None:
            return
        genre_items = sorted(genre_scores.items(), key=lambda item: item[1]["score"], reverse=True)
        parent_count: defaultdict[str, int] = defaultdict(int)
        kept_genres = []
        for (genre, subgenre), payload in genre_items:
            if subgenre and parent_count[genre] >= max_subgenres:
                continue
            if not subgenre and sum(1 for key, _ in kept_genres if key[1] == "") >= max_genres:
                continue
            kept_genres.append(((genre, subgenre), payload))
            parent_count[genre] += 1
            if len(kept_genres) >= max_genres + max_subgenres:
                break
        for (genre, subgenre), payload in kept_genres:
            connection.execute(
                """
                INSERT OR REPLACE INTO track_genres (
                    track_id, genre, subgenre, score, evidence_tags_json, rule_version
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    current_track_id,
                    genre,
                    subgenre,
                    min(1.0, payload["score"]),
                    json.dumps(payload["evidence"], ensure_ascii=False),
                    rules.get("version", "unknown"),
                ),
            )
            inserted_genres += 1

        facet_items = sorted(facet_scores.items(), key=lambda item: item[1]["score"], reverse=True)[:max_facets]
        for (facet_type, value), payload in facet_items:
            connection.execute(
                """
                INSERT OR REPLACE INTO track_facets (
                    track_id, facet_type, value, score, evidence_tags_json, rule_version
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    current_track_id,
                    facet_type,
                    value,
                    min(1.0, payload["score"]),
                    json.dumps(payload["evidence"], ensure_ascii=False),
                    rules.get("version", "unknown"),
                ),
            )
            inserted_facets += 1
        genre_scores = {}
        facet_scores = {}

    rows = connection.execute(
        """
        SELECT track_id, raw_tag, raw_tag_norm, normalized_weight
        FROM track_raw_tags
        WHERE normalized_weight >= ?
        ORDER BY track_id, normalized_weight DESC
        """,
        (min_weight,),
    )
    for row in rows:
        track_id = int(row["track_id"])
        if current_track_id is None:
            current_track_id = track_id
        if track_id != current_track_id:
            flush()
            current_track_id = track_id
        raw_norm = normalize_tag(row["raw_tag_norm"])
        tag_norm = canonical_tag(raw_norm, aliases)
        if tag_norm in ignored:
            continue
        weight = float(row["normalized_weight"])
        if tag_norm in genre_map:
            genre, subgenre = genre_map[tag_norm]
            key = (genre, subgenre)
            payload = genre_scores.setdefault(key, {"score": 0.0, "evidence": []})
            payload["score"] += weight * (1.15 if subgenre else 1.0)
            payload["evidence"].append({"tag": row["raw_tag"], "weight": round(weight, 3)})
            if subgenre:
                parent_payload = genre_scores.setdefault((genre, ""), {"score": 0.0, "evidence": []})
                parent_payload["score"] += weight * 0.45
                parent_payload["evidence"].append({"tag": row["raw_tag"], "weight": round(weight, 3), "via": subgenre})
        if tag_norm in facet_map:
            facet_type, value = facet_map[tag_norm]
            payload = facet_scores.setdefault((facet_type, value), {"score": 0.0, "evidence": []})
            payload["score"] += weight * 0.75
            payload["evidence"].append({"tag": row["raw_tag"], "weight": round(weight, 3)})
    flush()
    connection.commit()
    create_indexes(connection)
    connection.close()
    print(f"Applied genre rules. genres={inserted_genres}, facets={inserted_facets}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
