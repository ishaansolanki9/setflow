"""Prepare a DJ profile for live search, with optional picks and the FMA archive."""

import argparse
from collections import Counter
import csv
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import psycopg

from .archive import DEFAULT_ARCHIVE, fetch_archive
from .common import owner_dsn, write_manifest
from .load_data import read_features, read_genres, read_tracks, write_rows
from .load_dj_catalog import DEFAULT_CATALOG, GENRE_IDS, ROOT, load_dj_catalog, mix_vector, read_recordings


ARCHIVE_ID_OFFSET = 1_000_000_000
ARCHIVE_GENRE_OFFSET = 100_000
ARCHIVE_SOURCE = "https://github.com/mdeff/fma#data"
ARCHIVE_ALIASES = {"Hip-Hop": "Rap"}


def append_picks(connection, recordings):
    present = {row[0] for row in connection.execute("SELECT source_track_id FROM track WHERE source_track_id < %s",
                                                    (ARCHIVE_ID_OFFSET,))}
    artists = dict(connection.execute("SELECT artist_name, min(artist_id) FROM artist WHERE artist_id < %s GROUP BY artist_name",
                                      (ARCHIVE_ID_OFFSET,)))
    artist_id = max(artists.values(), default=0)
    missing = [track for track in recordings if track.catalog_id not in present]
    with connection.cursor() as cursor:
        cursor.executemany("INSERT INTO genre (genre_id, genre_name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                           ((genre_id, name) for name, genre_id in GENRE_IDS.items()))
        for track in missing:
            if track.artist not in artists:
                artist_id += 1
                artists[track.artist] = artist_id
                cursor.execute("INSERT INTO artist VALUES (%s, %s)", (artist_id, track.artist))
            row = cursor.execute("""
                INSERT INTO track (source_track_id, artist_id, title, duration_seconds) VALUES (%s, %s, %s, %s)
                RETURNING track_id
            """, (track.catalog_id, artists[track.artist], track.title, track.duration_seconds)).fetchone()
            track_id = row[0]
            cursor.executemany("INSERT INTO track_genre VALUES (%s, %s, %s)",
                               ((track_id, GENRE_IDS[name], i == 0) for i, name in enumerate(track.genres)))
            cursor.execute("INSERT INTO audio_feature (track_id, tempo_bpm, feature_vector) VALUES (%s, %s, %s)",
                           (track_id, track.mix_bpm, mix_vector(track)))
            cursor.execute("""
                INSERT INTO dj_track_source (track_id, source_url, selection_url, tempo_url, listed_bpm, musical_key)
                VALUES (%s, %s, %s, %s, %s, %s)
            """, (track_id, track.source_url, track.selection_url, track.tempo_url, track.listed_bpm, track.musical_key))
    return len(missing)


def append_archive(connection, archive_path):
    if connection.execute("SELECT 1 FROM dj_track_source WHERE catalog_kind = 'archive' LIMIT 1").fetchone():
        return 0
    print("Reading the verified Free Music Archive metadata…", flush=True)
    quality = Counter()
    csv.field_size_limit(16 * 1024 * 1024)
    with ZipFile(fetch_archive(archive_path)) as archive:
        source_genres = read_genres(archive)
        measured = read_features(archive, quality)
        tracks = read_tracks(archive, source_genres, measured, quality, metadata_only_limit=None)

    existing_genres = dict(connection.execute("SELECT genre_name, genre_id FROM genre"))
    canonical_names = {number: ARCHIVE_ALIASES.get(name, name) for number, name, _ in source_genres}
    genre_map = {number: existing_genres.get(canonical_names[number], ARCHIVE_GENRE_OFFSET + number)
                 for number, _, _ in source_genres}
    write_rows(connection, "COPY genre (genre_id, genre_name, parent_genre_id) FROM STDIN",
               ((genre_map[number], canonical_names[number], genre_map.get(parent))
                for number, _, parent in source_genres if canonical_names[number] not in existing_genres))

    artists = {}
    for track in tracks:
        artists.setdefault(track.artist_id, track.artist_name)
    write_rows(connection, "COPY artist (artist_id, artist_name) FROM STDIN",
               ((ARCHIVE_ID_OFFSET + source_id, name) for source_id, name in artists.items()))
    write_rows(connection, "COPY track (source_track_id, artist_id, title, duration_seconds) FROM STDIN",
               ((ARCHIVE_ID_OFFSET + track.source_id, ARCHIVE_ID_OFFSET + track.artist_id, track.title, track.duration_seconds)
                for track in tracks))
    ids = dict(connection.execute("SELECT source_track_id - %s, track_id FROM track WHERE source_track_id BETWEEN %s AND %s",
                                  (ARCHIVE_ID_OFFSET, ARCHIVE_ID_OFFSET, ARCHIVE_ID_OFFSET * 2 - 1)))

    def memberships():
        for track in tracks:
            direct = {genre_map[number] for number in track.direct_genres}
            for genre_id in {genre_map[number] for number in track.genres}:
                yield ids[track.source_id], genre_id, genre_id in direct

    write_rows(connection, "COPY track_genre (track_id, genre_id, is_direct) FROM STDIN", memberships())
    bpm_values = {source_id: values[0] for source_id, values in measured.items()
                  if source_id in ids and values[0] is not None and 40 <= values[0] <= 250}
    write_rows(connection, "COPY audio_feature (track_id, tempo_bpm) FROM STDIN",
               ((ids[source_id], bpm) for source_id, bpm in bpm_values.items()))
    write_rows(connection, """COPY dj_track_source (track_id, source_url, catalog_kind, external_id, listed_bpm, tempo_url)
                              FROM STDIN""",
               ((track_id, ARCHIVE_SOURCE, "archive", str(source_id), bpm_values.get(source_id),
                 ARCHIVE_SOURCE if source_id in bpm_values else None) for source_id, track_id in ids.items()))
    print(f"Imported {len(tracks):,} archive tracks with {len(bpm_values):,} source BPM values.", flush=True)
    return len(tracks)


def expand(connection, recordings, archive_path=None):
    connection.execute("SELECT pg_advisory_xact_lock(1052828)")
    source_table = connection.execute("SELECT to_regclass('public.dj_track_source')").fetchone()[0]
    if not source_table:
        load_dj_catalog(connection, recordings)
    connection.execute((ROOT / "database" / "studio.sql").read_text(encoding="utf-8"))
    added_picks = len(recordings) if not source_table else append_picks(connection, recordings)
    added_archive = append_archive(connection, archive_path) if archive_path is not None else 0
    connection.execute("ANALYZE")
    by_source = dict(connection.execute("SELECT catalog_kind, count(*) FROM dj_track_source GROUP BY catalog_kind"))
    with_bpm = connection.execute("SELECT count(*) FROM audio_feature WHERE tempo_bpm IS NOT NULL").fetchone()[0]
    return {"tracks_by_source": by_source, "tracks_with_bpm": with_bpm,
            "curated_added": added_picks, "archive_added": added_archive}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn")
    parser.add_argument("--archive", type=Path, default=DEFAULT_ARCHIVE)
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--curated-only", action="store_true", help="Prepare the chart picks without downloading the archive.")
    sources.add_argument("--online-only", action="store_true", help="Enable online search without loading seed tracks.")
    parser.add_argument("--manifest", type=Path, default=Path(".local/studio-catalog.json"))
    args = parser.parse_args()
    dsn = owner_dsn(parser, args.dsn)
    try:
        recordings = [] if args.online_only else read_recordings(DEFAULT_CATALOG.read_text(encoding="utf-8"))
        archive_path = None if args.online_only or args.curated_only else args.archive
        with psycopg.connect(dsn) as connection:
            results = expand(connection, recordings, archive_path)
        write_manifest(args.manifest, results)
    except (OSError, BadZipFile, ValueError, psycopg.Error) as error:
        parser.exit(1, f"Catalog expansion failed: {error}\n")
    for source, count in sorted(results["tracks_by_source"].items()):
        print(f"{source}: {count:,}")
    print(f"Tracks with BPM: {results['tracks_with_bpm']:,}")


if __name__ == "__main__":
    main()
