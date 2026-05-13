from __future__ import annotations

from db import DB_PATH, get_connection


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS tracks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    title TEXT NOT NULL,
    artist TEXT NOT NULL,
    album TEXT,
    cover_url TEXT,
    duration_ms INTEGER,
    tags TEXT,
    mood TEXT,
    language TEXT,
    energy REAL,
    familiarity REAL DEFAULT 0.5,
    playable INTEGER DEFAULT 1,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    theme TEXT,
    user_request TEXT,
    host_style TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS episode_segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    episode_id INTEGER NOT NULL,
    order_index INTEGER NOT NULL,
    type TEXT NOT NULL,
    track_id INTEGER,
    source TEXT,
    source_id TEXT,
    title TEXT,
    artist TEXT,
    album TEXT,
    cover_url TEXT,
    duration_ms INTEGER,
    tags TEXT,
    mood TEXT,
    energy REAL,
    host_text TEXT,
    audio_url TEXT,
    reason TEXT,
    FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE CASCADE,
    FOREIGN KEY (track_id) REFERENCES tracks(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    episode_id INTEGER,
    track_id INTEGER,
    feedback_type TEXT NOT NULL,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE SET NULL,
    FOREIGN KEY (track_id) REFERENCES tracks(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS track_blacklist (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL DEFAULT 'netease',
    source_id TEXT NOT NULL,
    title TEXT NOT NULL,
    artist TEXT NOT NULL,
    album TEXT,
    cover_url TEXT,
    duration_ms INTEGER,
    reason TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(source, source_id)
);

CREATE TABLE IF NOT EXISTS user_profile (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL UNIQUE,
    value TEXT NOT NULL,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_tracks_source_id ON tracks(source, source_id);
CREATE INDEX IF NOT EXISTS idx_episode_segments_episode ON episode_segments(episode_id, order_index);
CREATE INDEX IF NOT EXISTS idx_feedback_episode_track ON feedback(episode_id, track_id);
CREATE INDEX IF NOT EXISTS idx_track_blacklist_source_id ON track_blacklist(source, source_id);
"""


def init_db() -> None:
    connection = get_connection()
    try:
        connection.executescript(SCHEMA_SQL)
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(tracks)").fetchall()}
        if "cover_url" not in columns:
            connection.execute("ALTER TABLE tracks ADD COLUMN cover_url TEXT")
        segment_columns = {row["name"] for row in connection.execute("PRAGMA table_info(episode_segments)").fetchall()}
        segment_migrations = {
            "source": "TEXT",
            "source_id": "TEXT",
            "title": "TEXT",
            "artist": "TEXT",
            "album": "TEXT",
            "cover_url": "TEXT",
            "duration_ms": "INTEGER",
            "tags": "TEXT",
            "mood": "TEXT",
            "energy": "REAL",
        }
        for name, column_type in segment_migrations.items():
            if name not in segment_columns:
                connection.execute(f"ALTER TABLE episode_segments ADD COLUMN {name} {column_type}")
        connection.commit()
    finally:
        connection.close()


if __name__ == "__main__":
    init_db()
    print(f"Initialized database at {DB_PATH}")
