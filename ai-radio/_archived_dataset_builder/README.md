# Music Dataset Builder

This builds a compact recommendation reference database for the AI radio app.

The target is intentionally smaller than the raw sources:

- keep a usable subset, not the full MusicBrainz universe
- use strict matching only
- keep a small set of canonical genres and facets
- preserve raw Last.fm tags so rules can be rerun

Temporary and output paths default to `E:/ai-radio-datasets`.

## Chosen Sources

The default source is now the official MetaBrainz full export:

- Full export: `https://data.metabrainz.org/pub/musicbrainz/data/fullexport/20260429-002453/`
- Core dump: `mbdump.tar.bz2`, about `7GB`
- Used tables: `recording`, `artist_credit_name`, `isrc`

This avoids the MusicMoveArr torrent dependency. The builder imports Last.fm first, then scans the official MusicBrainz dump and keeps only recording rows that can strictly match the Last.fm artist/title set.

For speed, the builder extracts the required MetaBrainz tables once into `temp_dir/metabrainz_extract` and then reads normal TSV files on later runs. `isrc` is optional and disabled by default because genre recommendation does not need it; set `metabrainz_include_isrc` to `true` if you want the extra identifier pass.

The previous MusicMoveArr option is still supported:

- MusicMoveArr version: `2025-06-07`
- Package name in the upstream README: `MusicBrainz Tidal Spotify Dataset 07 June 2025.7z.torrent`
- Compressed size: about `4.5GB`
- Extracted CSV size: about `44.6GB`

The later `2025-07-06`, `2025-09-22`, and `2026-02-22` MusicMoveArr dumps are much larger and include Deezer; they are not needed for the first recommendation reference database.

For Last.fm, the default config uses:

- `renesemela_2020`
- GitHub: `renesemela/lastfm-dataset-2020`
- SQLite path after download: `datasets/lastfm_dataset_2020/lastfm_dataset_2020.db`

This source has artist/title metadata and 100 one-hot tags, so it is cleaner for strict matching than the original MSD-only `lastfm_tags.db`.

## Required Inputs

1. MetaBrainz `mbdump.tar.bz2`, or a MusicMoveArr CSV directory if `musicbrainz_source_type` is set to `musicmovearr_csv`.
2. One of the supported Last.fm sources:
   - `renesemela_2020`: one SQLite file with `metadata` and `tags`.
   - `official_msd`: official `lastfm_tags.db` plus MSD `unique_tracks.txt`.

The official Last.fm SQLite tag database normally stores MSD track ids and tags. It does not reliably contain artist/title/MBID, so it cannot be joined to MusicBrainz by itself. The builder checks for this and stops before making unsafe matches.

## Chinese Netease Seed

Chinese recommendation coverage is improved with a local Netease seed pass:

- `06_import_netease_seed.py` searches configured Chinese keywords/artists through the local `NeteaseCloudMusicApi`, probes playable URLs, and stores raw source tags in `netease_seed_tracks`.
- `07_tag_chinese_catalog.py` converts playable seed tracks into catalog rows with strict genres/facets such as `mandopop`, `chinese folk`, `c-rap`, `cantonese pop`, `locale:chinese`, `mood:sad`, and `vocal:acoustic`.
- These rows are merged into the same `music_dataset.sqlite` with `source_quality = 'netease_seed'`.

This seed data is intentionally curated and small. It is designed to improve Chinese playback candidates first; it is not a complete Netease mirror.

## Setup

Copy the example config and edit paths:

```powershell
Copy-Item dataset_builder/configs/source_paths.example.json dataset_builder/configs/source_paths.local.json
```

Then run:

```powershell
python dataset_builder/scripts/00_inspect_sources.py --config dataset_builder/configs/source_paths.local.json
python dataset_builder/scripts/02_import_lastfm_sqlite.py --config dataset_builder/configs/source_paths.local.json
python dataset_builder/scripts/01_import_musicbrainz_csv.py --config dataset_builder/configs/source_paths.local.json
python dataset_builder/scripts/03_match_lastfm_to_mb.py --config dataset_builder/configs/source_paths.local.json
python dataset_builder/scripts/04_apply_genre_rules.py --config dataset_builder/configs/source_paths.local.json
python dataset_builder/scripts/06_import_netease_seed.py --config dataset_builder/configs/source_paths.local.json
python dataset_builder/scripts/07_tag_chinese_catalog.py --config dataset_builder/configs/source_paths.local.json
python dataset_builder/scripts/05_export_outputs.py --config dataset_builder/configs/source_paths.local.json
```

Or run every step:

```powershell
python dataset_builder/scripts/run_all.py --config dataset_builder/configs/source_paths.local.json
```

Outputs:

- `output/music_dataset.sqlite`
- `output/tracks.csv`
- `output/track_tags.csv`
- `output/tracks.jsonl`
- `output/quality_report.json`
