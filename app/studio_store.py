"""Queries for the DJ catalog, with the original benchmark workload kept separate."""

from psycopg.errors import ForeignKeyViolation

from app import db


TRACK_FIELDS = """
    t.track_id, t.title, a.artist_name, t.duration_seconds, f.tempo_bpm, f.energy,
    s.musical_key, s.source_url, s.catalog_kind, s.tempo_entered, s.external_id, s.intensity_rating,
    ARRAY(SELECT g.genre_name FROM track_genre AS tg JOIN genre AS g USING (genre_id)
          WHERE tg.track_id = t.track_id ORDER BY tg.is_direct DESC, g.genre_name) AS genres
"""
TRACK_FROM = """
    FROM track AS t JOIN artist AS a USING (artist_id)
    JOIN dj_track_source AS s USING (track_id) LEFT JOIN audio_feature AS f USING (track_id)
"""


def ready():
    return db.fetch("""SELECT to_regprocedure(
        'public.save_musicbrainz_recording(uuid,text,text,integer,double precision,text)') IS NOT NULL AS ready
    """)[0]["ready"]


def counts():
    return db.fetch("""
        SELECT (SELECT count(*) FROM track) AS total,
               (SELECT count(*) FROM dj_track_source WHERE catalog_kind = 'curated') AS picks,
               (SELECT count(*) FROM audio_feature WHERE tempo_bpm IS NOT NULL) AS tempo
    """)[0]


def get_tracks(ids):
    if not ids:
        return []
    return db.fetch(f"SELECT {TRACK_FIELDS} {TRACK_FROM} WHERE t.track_id = ANY(%s::bigint[])", (list(ids),))


def recordings_by_mbid(ids):
    return {row["external_id"]: row for row in db.fetch(f"""
        SELECT {TRACK_FIELDS} {TRACK_FROM}
        WHERE s.catalog_kind = 'musicbrainz' AND s.external_id = ANY(%s::text[])
    """, (list(ids),))}


def musicbrainz_recording(row):
    return {"id": row["external_id"], "title": row["title"], "artist": row["artist_name"],
            "duration": row["duration_seconds"], "url": row["source_url"]}


def saved_recordings(*, exclude=(), recent=False):
    return db.fetch(f"""
        WITH recent_sets AS (
            SELECT set_id FROM dj_set WHERE status = 'COMPLETED' AND %(recent)s::boolean
            ORDER BY performed_at DESC, set_id DESC LIMIT 3
        )
        SELECT {TRACK_FIELDS} {TRACK_FROM}
        WHERE s.catalog_kind = 'musicbrainz'
          AND NOT (t.track_id = ANY(%(exclude)s::bigint[]))
          AND NOT EXISTS (
                SELECT 1 FROM set_track JOIN recent_sets USING (set_id) WHERE track_id = t.track_id)
        ORDER BY t.track_id
    """, {"exclude": list(exclude), "recent": recent})


def save_recording(recording, bpm, key):
    with db.connect() as connection:
        return _save_recording(connection, recording, bpm, key)


def _save_recording(connection, recording, bpm=None, key=None):
    if recording.get("track_id") is not None:
        row = connection.execute("""
            SELECT track_id FROM dj_track_source WHERE track_id = %s AND catalog_kind = 'local' AND external_id = %s
        """, (recording["track_id"], recording["id"])).fetchone()
        if row is None:
            raise ForeignKeyViolation("The local track is missing.")
        return row["track_id"]
    return connection.execute("""
        SELECT save_musicbrainz_recording(%s::uuid, %s, %s, %s, %s, %s) AS track_id
    """, (recording["id"], recording["title"], recording["artist"], recording.get("duration"), bpm, key)).fetchone()["track_id"]


def append_recordings(set_id, current, recordings):
    with db.connect() as connection:
        track_ids = {row["id"]: _save_recording(connection, row) for row in sorted(recordings, key=lambda row: row["id"])}
        db._apply_order(connection, set_id, current, (*current, *(track_ids[row["id"]] for row in recordings)))


def rate_recording(recording, rating):
    with db.connect() as connection:
        track_id = _save_recording(connection, recording)
        connection.execute("SELECT set_track_intensity(%s, %s::smallint)", (track_id, rating))
