"""
Build music_dataset.sqlite from Netease Cloud Music search results.

Usage: python _build_dataset.py
Requires: NCMApiRuntime running at http://localhost:3000
"""

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path

import httpx

NCM_BASE = "http://localhost:3000"
OUTPUT_DIR = Path("E:/ai-radio-datasets/output")
OUTPUT_DB = OUTPUT_DIR / "music_dataset.sqlite"
RESULTS_PER_KEYWORD = 300
PAGE_SIZE = 100  # max per Netease API call

KEYWORDS = {
    "mood": ["伤感", "安静", "治愈", "燃", "浪漫", "快乐", "悲伤", "放松", "丧", "温暖", "深情"],
    "style": ["说唱", "摇滚", "民谣", "电子", "R&B", "古风", "流行", "爵士", "蓝调", "独立", "轻音乐", "嘻哈"],
    "scene": ["夜晚", "工作", "通勤", "睡前", "雨天", "旅行", "运动"],
    "locale": ["华语", "欧美", "日语", "韩语"],
}

CLIENT = httpx.Client(timeout=15.0)

seen_ids: set[int] = set()
total_collected = 0


def norm(text: str) -> str:
    """Normalize title/artist for matching."""
    v = str(text or "").lower()
    v = re.sub(r"\([^)]*\)|\[[^\]]*\]", "", v)
    v = re.sub(r"（[^）]*）|【[^】]*】", "", v)
    return "".join(c for c in v if c.isalnum() or "一" <= c <= "鿿" or c in " ,&/")


def init_db():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if OUTPUT_DB.exists():
        OUTPUT_DB.unlink()
    conn = sqlite3.connect(str(OUTPUT_DB))
    conn.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE tracks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            artist_name TEXT NOT NULL,
            duration_ms INTEGER,
            source_quality TEXT DEFAULT 'netease_seed',
            title_norm TEXT,
            artist_norm TEXT,
            source_id INTEGER
        );
        CREATE TABLE track_genres (
            track_id INTEGER NOT NULL,
            genre TEXT NOT NULL,
            subgenre TEXT NOT NULL DEFAULT '',
            score REAL DEFAULT 1.0,
            FOREIGN KEY (track_id) REFERENCES tracks(id)
        );
        CREATE TABLE track_facets (
            track_id INTEGER NOT NULL,
            facet_type TEXT NOT NULL,
            value TEXT NOT NULL,
            score REAL DEFAULT 1.0,
            FOREIGN KEY (track_id) REFERENCES tracks(id)
        );
        CREATE INDEX idx_tracks_norm ON tracks(title_norm, artist_norm);
        CREATE INDEX idx_genre_track ON track_genres(track_id);
        CREATE INDEX idx_facet_track ON track_facets(track_id);
    """)
    return conn


def parse_song(song: dict) -> dict | None:
    sid = song.get("id")
    if not sid:
        return None
    artists = song.get("artists") or song.get("ar") or []
    album = song.get("album") or song.get("al") or {}
    artist_names = ", ".join(a.get("name", "") for a in artists if a.get("name"))
    title = str(song.get("name", "")).strip()
    if not title or not artist_names:
        return None
    return {
        "source_id": int(sid),
        "title": title,
        "artist": artist_names,
        "album": album.get("name"),
        "cover_url": album.get("picUrl"),
        "duration_ms": song.get("duration") or song.get("dt"),
    }


def search_keyword(keyword: str, tag_type: str) -> list[dict]:
    """Search Netease for a keyword, return parsed songs."""
    songs = []
    offset = 0
    retries = 0
    while len(songs) < RESULTS_PER_KEYWORD and offset < 500:
        try:
            resp = CLIENT.post(
                f"{NCM_BASE}/search",
                data={"keywords": keyword, "limit": str(PAGE_SIZE), "offset": str(offset)},
            )
            resp.raise_for_status()
            data = resp.json()
            items = (data.get("result") or {}).get("songs") or []
            if not items:
                break
            for item in items:
                song = parse_song(item)
                if song and song["source_id"] not in seen_ids:
                    song["_tag"] = keyword
                    song["_tag_type"] = tag_type
                    songs.append(song)
                    seen_ids.add(song["source_id"])
            if len(items) < PAGE_SIZE:
                break
            offset += PAGE_SIZE
            time.sleep(0.3)
        except Exception as e:
            retries += 1
            if retries > 3:
                break
            print(f"  [retry {retries}] {keyword} offset={offset}: {e}")
            time.sleep(2)
    return songs


def store_songs(conn: sqlite3.Connection, songs: list[dict]):
    global total_collected
    cursor = conn.cursor()
    for song in songs:
        tn = norm(song["title"])
        an = norm(song["artist"])
        cursor.execute(
            """INSERT INTO tracks (title, artist_name, duration_ms, source_quality, title_norm, artist_norm, source_id)
               VALUES (?, ?, ?, 'netease_seed', ?, ?, ?)""",
            (song["title"], song["artist"], song["duration_ms"], tn, an, song["source_id"]),
        )
        track_id = cursor.lastrowid
        tag = song["_tag"]
        tag_type = song["_tag_type"]
        # genre: tag_type → genre, tag → subgenre
        cursor.execute(
            "INSERT INTO track_genres (track_id, genre, subgenre, score) VALUES (?, ?, ?, 1.0)",
            (track_id, tag_type, tag),
        )
        # facet
        cursor.execute(
            "INSERT INTO track_facets (track_id, facet_type, value, score) VALUES (?, ?, ?, 1.0)",
            (track_id, tag_type, tag),
        )
        # locale facet
        if tag_type == "locale":
            cursor.execute(
                "INSERT INTO track_facets (track_id, facet_type, value, score) VALUES (?, ?, ?, 1.0)",
                (track_id, "locale", tag),
            )
    conn.commit()
    total_collected += len(songs)
    print(f"  stored {len(songs)} songs (total: {total_collected})")


def main():
    print(f"Output: {OUTPUT_DB}")
    conn = init_db()
    print(f"Keywords: {sum(len(v) for v in KEYWORDS.values())} total")

    for tag_type, keywords in KEYWORDS.items():
        for kw in keywords:
            print(f"\n[{tag_type}] {kw}")
            songs = search_keyword(kw, tag_type)
            if songs:
                store_songs(conn, songs)
            else:
                print("  (no new songs found)")

    print(f"\nDone! Total unique songs: {total_collected}")
    conn.close()


if __name__ == "__main__":
    main()
