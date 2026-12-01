"""Queries for the DJ catalog, with the original benchmark workload kept separate."""

from app import db


TRACK_FIELDS = """
    t.track_id, t.title, a.artist_name, t.duration_seconds, f.tempo_bpm,
    s.musical_key, s.source_url, s.catalog_kind, s.tempo_entered,
    ARRAY(SELECT g.genre_name FROM track_genre AS tg JOIN genre AS g USING (genre_id)
          WHERE tg.track_id = t.track_id ORDER BY tg.is_direct DESC, g.genre_name) AS genres
"""
TRACK_FROM = """
    FROM track AS t JOIN artist AS a USING (artist_id)
    JOIN dj_track_source AS s USING (track_id) LEFT JOIN audio_feature AS f USING (track_id)
"""
PICK_ORDER = "(s.catalog_kind = 'curated') DESC, (s.catalog_kind = 'musicbrainz') DESC, lower(t.title), t.track_id"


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


def search(*, text="", genre=None, source=None, low=None, high=None, page=0, per_page=50, count=True):
    clauses, params = [], {}
    for index, word in enumerate(text.strip().split()[:8]):
        param = f"word{index}"
        pattern = word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        clauses.append(f"(t.title ILIKE %({param})s OR a.artist_name ILIKE %({param})s)")
        params[param] = f"%{pattern}%"
    if source:
        clauses.append("s.catalog_kind = %(source)s")
        params["source"] = source
    if genre:
        clauses.append("EXISTS (SELECT 1 FROM track_genre WHERE track_id = t.track_id AND genre_id = %(genre)s)")
        params["genre"] = genre
    for value, op, name in ((low, ">=", "low"), (high, "<=", "high")):
        if value is not None:
            clauses.append(f"f.tempo_bpm {op} %({name})s")
            params[name] = value
    filters = "WHERE " + " AND ".join(clauses) if clauses else ""
    with db.connect() as connection:
        total = connection.execute("SELECT count(*) AS n " + TRACK_FROM + filters, params).fetchone()["n"] if count else None
        if total is not None:
            page = min(page, max(0, (total - 1) // per_page))
        result = connection.execute(f"""SELECT {TRACK_FIELDS} {TRACK_FROM} {filters}
            ORDER BY {PICK_ORDER} LIMIT %(limit)s OFFSET %(offset)s
            """, {**params, "limit": per_page, "offset": page * per_page}).fetchall()
    return result, total, page


def get_tracks(ids):
    if not ids:
        return []
    return db.fetch(f"SELECT {TRACK_FIELDS} {TRACK_FROM} WHERE t.track_id = ANY(%s::bigint[])", (list(ids),))


def candidates(genre_id=None, source=None, exclude=(), recent=False):
    return db.fetch(f"""
        WITH recent_sets AS (
            SELECT set_id FROM dj_set WHERE status = 'COMPLETED' AND %(recent)s::boolean
            ORDER BY performed_at DESC, set_id DESC LIMIT 3
        )
        SELECT {TRACK_FIELDS} {TRACK_FROM}
        WHERE (f.tempo_bpm IS NOT NULL OR s.catalog_kind <> 'archive')
          AND (%(source)s::text IS NULL OR s.catalog_kind = %(source)s)
          AND (%(genre)s::integer IS NULL OR EXISTS (
                SELECT 1 FROM track_genre WHERE track_id = t.track_id AND genre_id = %(genre)s))
          AND NOT (t.track_id = ANY(%(exclude)s::bigint[]))
          AND NOT EXISTS (
                SELECT 1 FROM set_track JOIN recent_sets USING (set_id) WHERE track_id = t.track_id)
        ORDER BY t.track_id
    """, {"source": source, "genre": genre_id, "exclude": list(exclude), "recent": recent})


def save_recording(recording, bpm, key):
    with db.connect() as connection:
        return connection.execute("""
            SELECT save_musicbrainz_recording(%s::uuid, %s, %s, %s, %s, %s) AS track_id
        """, (recording["id"], recording["title"], recording["artist"], recording.get("duration"), bpm, key)).fetchone()["track_id"]
