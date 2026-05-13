from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from common import ROOT, connect_output_db, create_indexes, init_schema, load_config, normalize_text, parse_args


CONNECT_TIMEOUT_SECONDS = 1.0
READ_TIMEOUT_SECONDS = 3.0
PROBE_WORKERS = 8


def request_json(base_url: str, path: str, params: dict[str, Any], cookie: str | None = None) -> dict:
    request_params = dict(params)
    query = urllib.parse.urlencode(request_params)
    url = f"{base_url.rstrip('/')}{path}?{query}"
    request = urllib.request.Request(url, headers={"Cookie": cookie} if cookie else {})
    with urllib.request.urlopen(request, timeout=READ_TIMEOUT_SECONDS) as response:
        return json.loads(response.read().decode("utf-8", errors="replace"))


def parse_search_payload(payload: dict) -> list[dict]:
    songs = (payload.get("result") or {}).get("songs") or []
    tracks: list[dict] = []
    for song in songs:
        artists = song.get("artists") or song.get("ar") or []
        album = song.get("album") or song.get("al") or {}
        source_id = str(song.get("id") or "")
        if not source_id:
            continue
        artist_name = ", ".join(artist.get("name", "") for artist in artists if artist.get("name"))
        tracks.append(
            {
                "source_id": source_id,
                "title": song.get("name") or "Unknown Title",
                "artist_name": artist_name or "Unknown Artist",
                "album": album.get("name"),
                "cover_url": album.get("picUrl"),
                "duration_ms": song.get("duration") or song.get("dt"),
            }
        )
    return tracks


def load_netease_cookie(config: dict) -> str | None:
    configured = str(config.get("netease_cookie") or "").strip()
    if configured:
        return configured
    env_cookie = os.getenv("NETEASE_COOKIE")
    if env_cookie:
        return env_cookie.strip()
    env_path = ROOT / "server" / ".env"
    if not env_path.exists():
        return None
    for line in env_path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        if not line.strip().startswith("NETEASE_COOKIE="):
            continue
        return line.split("=", 1)[1].strip().strip('"').strip("'") or None
    return None


def search_tracks(base_url: str, query: str, limit: int, cookie: str | None = None) -> list[dict]:
    payload = request_json(base_url, "/search", {"keywords": query, "limit": limit}, cookie=cookie)
    tracks = parse_search_payload(payload)
    if tracks:
        return tracks[:limit]
    payload = request_json(base_url, "/cloudsearch", {"keywords": query, "limit": limit}, cookie=cookie)
    return parse_search_payload(payload)[:limit]


def classify_song_playable(base_url: str, track: dict, cookie: str | None = None) -> dict:
    try:
        payload = request_json(base_url, "/song/url", {"id": track["source_id"], "br": 320000}, cookie=cookie)
    except Exception:
        return {"playable": False, "reason": "api_error", "url_code": None, "trial_seconds": None}
    entries = payload.get("data") or []
    if not entries:
        return {"playable": False, "reason": "no_data", "url_code": payload.get("code"), "trial_seconds": None}
    entry = entries[0]
    trial_info = entry.get("freeTrialInfo") or {}
    trial_seconds = None
    if isinstance(trial_info, dict) and trial_info.get("end") is not None:
        try:
            trial_seconds = float(trial_info.get("end")) - float(trial_info.get("start") or 0)
        except (TypeError, ValueError):
            trial_seconds = None
    if not entry.get("url"):
        reason = "trial_or_free_trial_no_full_url" if (
            entry.get("freeTrialInfo") or entry.get("freeTrialPrivilege") or entry.get("freeTimeTrialPrivilege")
        ) else "no_url"
        return {"playable": False, "reason": reason, "url_code": entry.get("code"), "trial_seconds": trial_seconds}
    if entry.get("freeTrialInfo"):
        return {"playable": False, "reason": "trial_url", "url_code": entry.get("code"), "trial_seconds": trial_seconds}
    time_ms = entry.get("time")
    duration_ms = track.get("duration_ms")
    if isinstance(time_ms, (int, float)) and isinstance(duration_ms, (int, float)) and time_ms < duration_ms * 0.7:
        return {"playable": False, "reason": "short_url_duration", "url_code": entry.get("code"), "trial_seconds": (time_ms / 1000 if time_ms else None)}
    return {"playable": True, "reason": "ok_full_url", "url_code": entry.get("code"), "trial_seconds": None}


def ensure_seed_columns(connection) -> None:
    existing = {row["name"] for row in connection.execute("PRAGMA table_info(netease_seed_tracks)").fetchall()}
    for name, definition in {
        "playable_reason": "TEXT",
        "url_code": "INTEGER",
        "trial_seconds": "REAL",
    }.items():
        if name not in existing:
            connection.execute(f"ALTER TABLE netease_seed_tracks ADD COLUMN {name} {definition}")
    connection.commit()


def seed_items(config: dict) -> list[dict]:
    configured = config.get("netease_seed_queries") or []
    items: list[dict] = []
    for item in configured:
        if isinstance(item, str):
            items.append({"query": item, "tags": []})
        elif isinstance(item, dict) and item.get("query"):
            items.append({"query": str(item["query"]), "tags": list(item.get("tags") or [])})
    return items


def main() -> int:
    args = parse_args()
    config = load_config(args.config)
    base_url = str(config.get("netease_base_url") or "http://localhost:3000").rstrip("/")
    cookie = load_netease_cookie(config)
    limit = int(config.get("netease_seed_limit_per_query") or 25)
    probe_playable = bool(config.get("netease_seed_probe_playable", True))
    items = seed_items(config)
    if not items:
        raise RuntimeError("No netease_seed_queries configured.")

    connection = connect_output_db(config)
    init_schema(connection)
    ensure_seed_columns(connection)

    seen: set[str] = set()
    collected: list[dict] = []
    failures: list[dict] = []
    for index, item in enumerate(items, start=1):
        query = item["query"]
        tags = item["tags"]
        try:
            tracks = search_tracks(base_url, query, limit, cookie=cookie)
        except Exception as exc:
            failures.append({"query": query, "reason": str(exc)})
            continue
        for track in tracks:
            source_id = str(track.get("source_id") or "")
            if not source_id or source_id in seen:
                continue
            seen.add(source_id)
            collected.append({**track, "source_label": query, "raw_tags": tags})
        print(f"Netease seed query {index}/{len(items)}: {query} collected={len(collected)}")
        time.sleep(0.15)

    if probe_playable and collected:
        playable_ids: set[str] = set()
        probe_results: dict[str, dict] = {}
        with ThreadPoolExecutor(max_workers=min(PROBE_WORKERS, len(collected))) as executor:
            futures = {executor.submit(classify_song_playable, base_url, track, cookie): track for track in collected}
            for future in as_completed(futures):
                track = futures[future]
                try:
                    result = future.result()
                    probe_results[str(track["source_id"])] = result
                    if result.get("playable"):
                        playable_ids.add(str(track["source_id"]))
                except Exception:
                    probe_results[str(track["source_id"])] = {"playable": False, "reason": "api_error", "url_code": None, "trial_seconds": None}
        for track in collected:
            result = probe_results.get(str(track["source_id"])) or {}
            track["playable"] = 1 if str(track["source_id"]) in playable_ids else 0
            track["playable_reason"] = result.get("reason") or ("ok_full_url" if track["playable"] else "unknown")
            track["url_code"] = result.get("url_code")
            track["trial_seconds"] = result.get("trial_seconds")
    else:
        for track in collected:
            track["playable"] = 1
            track["playable_reason"] = "not_probed"
            track["url_code"] = None
            track["trial_seconds"] = None

    connection.executemany(
        """
        INSERT OR REPLACE INTO netease_seed_tracks (
            source_id, title, title_norm, artist_name, artist_norm, album, duration_ms,
            cover_url, playable, playable_reason, url_code, trial_seconds, source_label, raw_tags_json
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                str(track["source_id"]),
                str(track["title"]),
                normalize_text(track["title"]),
                str(track["artist_name"]),
                normalize_text(track["artist_name"]),
                track.get("album"),
                track.get("duration_ms"),
                track.get("cover_url"),
                int(track.get("playable") or 0),
                track.get("playable_reason"),
                track.get("url_code"),
                track.get("trial_seconds"),
                str(track["source_label"]),
                json.dumps(track.get("raw_tags") or [], ensure_ascii=False),
            )
            for track in collected
        ],
    )
    connection.commit()
    create_indexes(connection)
    seed_count = connection.execute("SELECT COUNT(*) AS n FROM netease_seed_tracks").fetchone()["n"]
    playable_count = connection.execute("SELECT COUNT(*) AS n FROM netease_seed_tracks WHERE playable = 1").fetchone()["n"]
    connection.close()
    print(f"Netease seed import complete. collected={len(collected)} seed_tracks={seed_count} playable={playable_count} failures={len(failures)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
