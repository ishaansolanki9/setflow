"""Load the local tracks CSV without replacing existing tracks or sets."""

import argparse
from pathlib import Path

import psycopg

from .build_local_catalog import DEFAULT_CSV
from .common import owner_dsn
from .expand_catalog import expand
from .load_dj_catalog import ROOT


def import_catalog(connection, path):
    connection.execute("SELECT pg_advisory_xact_lock(1052828)")
    if connection.execute("SELECT to_regclass('public.dj_track_source')").fetchone()[0] is None:
        expand(connection, [])
    elif connection.execute("SELECT to_regprocedure('public.setflow_search_text(text)')").fetchone()[0] is None:
        connection.execute((ROOT / "database" / "studio.sql").read_text(encoding="utf-8"))
    connection.execute((ROOT / "database" / "local_catalog.sql").read_text(encoding="utf-8"))
    connection.execute("""
        CREATE TEMP TABLE incoming_recording (
            recording_id text PRIMARY KEY CHECK (btrim(recording_id) <> ''),
            title text NOT NULL CHECK (btrim(title) <> ''),
            artist text NOT NULL CHECK (btrim(artist) <> ''),
            album text,
            genre text NOT NULL CHECK (btrim(genre) <> ''),
            bpm double precision NOT NULL CHECK (bpm BETWEEN 40 AND 250),
            duration_seconds integer CHECK (duration_seconds > 0),
            energy double precision CHECK (energy BETWEEN 0 AND 1),
            popularity smallint CHECK (popularity BETWEEN 0 AND 100),
            source text NOT NULL,
            source_url text NOT NULL CHECK (source_url LIKE 'https://%')
        ) ON COMMIT DROP
    """)
    with path.open("rb") as handle, connection.cursor() as cursor:
        with cursor.copy("COPY incoming_recording FROM STDIN WITH (FORMAT CSV, HEADER MATCH)") as copy:
            while chunk := handle.read(1_048_576):
                copy.write(chunk)
    count = connection.execute("SELECT count(*) FROM incoming_recording").fetchone()[0]
    if not count:
        raise ValueError("The CSV has no tracks.")
    connection.execute("""
        CREATE TEMP TABLE incoming_artist ON COMMIT DROP AS
            SELECT a.artist, min(p.artist_id) AS artist_id
            FROM (SELECT DISTINCT artist FROM incoming_recording) AS a
            LEFT JOIN artist AS p ON p.artist_name = a.artist
            GROUP BY a.artist;
        UPDATE incoming_artist SET artist_id = nextval('public.musicbrainz_source_ids') WHERE artist_id IS NULL;
        INSERT INTO artist (artist_id, artist_name)
            SELECT artist_id, artist FROM incoming_artist ON CONFLICT (artist_id) DO NOTHING;
        CREATE UNIQUE INDEX ON incoming_artist (artist);

        CREATE TEMP TABLE incoming_track ON COMMIT DROP AS
            SELECT r.recording_id, r.title, r.album, r.genre, r.bpm, r.duration_seconds,
                   r.energy, r.popularity, r.source, r.source_url, a.artist_id, r.artist,
                   coalesce(t.source_track_id, nextval('public.musicbrainz_source_ids')) AS source_track_id
            FROM incoming_recording AS r
            JOIN incoming_artist AS a USING (artist)
            LEFT JOIN dj_track_source AS d ON d.catalog_kind = 'local' AND d.external_id = r.recording_id
            LEFT JOIN track AS t USING (track_id);
        INSERT INTO track (source_track_id, artist_id, title, duration_seconds)
            SELECT source_track_id, artist_id, title, duration_seconds FROM incoming_track
            ON CONFLICT (source_track_id) DO UPDATE
                SET artist_id = excluded.artist_id, title = excluded.title, duration_seconds = excluded.duration_seconds
                WHERE (track.artist_id, track.title, track.duration_seconds)
                      IS DISTINCT FROM (excluded.artist_id, excluded.title, excluded.duration_seconds);
        ALTER TABLE incoming_track ADD COLUMN track_id bigint;
        UPDATE incoming_track AS r SET track_id = t.track_id FROM track AS t
            WHERE t.source_track_id = r.source_track_id;
        CREATE UNIQUE INDEX ON incoming_track (track_id);
        ANALYZE incoming_track;

        INSERT INTO dj_track_source (track_id, catalog_kind, external_id, source_url, listed_bpm, tempo_url)
            SELECT track_id, 'local', recording_id, source_url, bpm, source_url FROM incoming_track
            ON CONFLICT (track_id) DO UPDATE SET source_url = excluded.source_url, listed_bpm = excluded.listed_bpm,
                tempo_url = excluded.tempo_url
                WHERE (dj_track_source.source_url, dj_track_source.listed_bpm, dj_track_source.tempo_url)
                      IS DISTINCT FROM (excluded.source_url, excluded.listed_bpm, excluded.tempo_url);
        INSERT INTO audio_feature (track_id, tempo_bpm, energy)
            SELECT track_id, bpm, energy FROM incoming_track
            ON CONFLICT (track_id) DO UPDATE SET tempo_bpm = excluded.tempo_bpm, energy = excluded.energy
                WHERE (audio_feature.tempo_bpm, audio_feature.energy)
                      IS DISTINCT FROM (excluded.tempo_bpm, excluded.energy);

        CREATE TEMP TABLE incoming_genre ON COMMIT DROP AS
            SELECT r.track_id, btrim(item.name) AS genre_name, min(item.position) = 1 AS primary_genre
            FROM incoming_track AS r
            CROSS JOIN LATERAL unnest(string_to_array(r.genre, '|')) WITH ORDINALITY AS item(name, position)
            WHERE btrim(item.name) <> ''
            GROUP BY r.track_id, btrim(item.name);
        INSERT INTO genre (genre_id, genre_name)
            SELECT (SELECT coalesce(max(genre_id), 0) FROM genre) + row_number() OVER (ORDER BY input.genre_name),
                   input.genre_name
            FROM (SELECT DISTINCT genre_name FROM incoming_genre) AS input
            WHERE NOT EXISTS (SELECT FROM genre WHERE genre.genre_name = input.genre_name);
        INSERT INTO track_genre (track_id, genre_id, is_direct)
            SELECT i.track_id, g.genre_id, i.primary_genre FROM incoming_genre AS i JOIN genre AS g USING (genre_name)
            ON CONFLICT (track_id, genre_id) DO UPDATE SET is_direct = excluded.is_direct
                WHERE track_genre.is_direct IS DISTINCT FROM excluded.is_direct;
        CREATE INDEX ON incoming_genre (track_id, genre_name);
        DELETE FROM track_genre AS tg USING incoming_track AS i, genre AS g
            WHERE tg.track_id = i.track_id AND tg.genre_id = g.genre_id
              AND NOT EXISTS (SELECT FROM incoming_genre WHERE track_id = i.track_id AND genre_name = g.genre_name);

        DELETE FROM local_recording AS l WHERE NOT EXISTS (SELECT FROM incoming_track WHERE track_id = l.track_id);
        INSERT INTO local_recording (track_id, album, title_search, artist_search, popularity, source_name)
            SELECT track_id, coalesce(album, ''), setflow_search_text(title), setflow_search_text(artist),
                   popularity, source FROM incoming_track
            ON CONFLICT (track_id) DO UPDATE SET album = excluded.album, title_search = excluded.title_search,
                artist_search = excluded.artist_search, popularity = excluded.popularity, source_name = excluded.source_name
                WHERE (local_recording.album, local_recording.title_search, local_recording.artist_search,
                       local_recording.popularity, local_recording.source_name)
                      IS DISTINCT FROM
                      (excluded.album, excluded.title_search, excluded.artist_search, excluded.popularity, excluded.source_name);
        ANALYZE track;
        ANALYZE artist;
        ANALYZE genre;
        ANALYZE track_genre;
        ANALYZE audio_feature;
        ANALYZE dj_track_source;
        ANALYZE local_recording;
    """)
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, default=DEFAULT_CSV)
    parser.add_argument("--dsn")
    args = parser.parse_args()
    dsn = owner_dsn(parser, args.dsn)
    try:
        with psycopg.connect(dsn) as connection:
            print(f"Importing {args.csv}…", flush=True)
            count = import_catalog(connection, args.csv)
    except (OSError, ValueError, psycopg.Error) as error:
        parser.exit(1, f"Could not import the catalog: {error}\n")
    print(f"Indexed {count:,} local tracks.")


if __name__ == "__main__":
    main()
