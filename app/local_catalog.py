"""Indexed search and bridge candidates for the imported DJ catalog."""

from app import db
from app.mixing import discovery_genres, genre_profile, tempo_alignment
from app.studio_store import TRACK_FIELDS, TRACK_FROM


def available():
    exists = db.fetch("SELECT to_regclass('public.local_recording') IS NOT NULL AS present")[0]["present"]
    return exists and db.fetch("SELECT EXISTS (SELECT FROM local_recording) AS present")[0]["present"]


def search(term, mode, within="", *, limit=200, offset=0):
    field, extra_field = {
        "Track": ("title_search", "artist_search"),
        "Artist": ("artist_search", "title_search"),
        "Album": ("album_search", "artist_search"),
    }[mode]
    match = f"l.{field} LIKE '%%' || n.term || '%%'"
    exact = f"l.{field} = n.term"
    if mode == "Track":
        match += " OR l.search_document @@ plainto_tsquery('simple', n.term)"
        exact += """ OR n.term = l.title_search || ' ' || l.artist_search
                     OR n.term = l.artist_search || ' ' || l.title_search"""
    return db.fetch(f"""
        WITH needle AS (
            SELECT setflow_search_text(%(term)s) AS term, setflow_search_text(%(within)s) AS within
        ),
        matches AS (
            SELECT
                l.track_id, l.title_search, l.artist_search, l.album, l.popularity,
                CASE WHEN {exact} THEN 0 WHEN l.{field} LIKE n.term || '%%' THEN 1 ELSE 2 END AS relevance
            FROM local_recording AS l CROSS JOIN needle AS n
            WHERE n.term <> '' AND ({match}) AND l.{extra_field} LIKE '%%' || n.within || '%%'
        ),
        recordings AS (
            SELECT DISTINCT ON (title_search, artist_search)
                track_id, title_search, artist_search, album, popularity, relevance
            FROM matches
            ORDER BY title_search, artist_search, relevance, popularity DESC NULLS LAST, track_id
        ),
        page AS (
            SELECT *, count(*) OVER () AS total FROM recordings
            ORDER BY relevance, CASE WHEN %(track_mode)s THEN popularity END DESC NULLS LAST,
                     title_search, artist_search, track_id
            LIMIT %(limit)s OFFSET %(offset)s
        )
        SELECT {TRACK_FIELDS}, p.album, p.total
        {TRACK_FROM} JOIN page AS p USING (track_id)
        ORDER BY p.relevance, CASE WHEN %(track_mode)s THEN p.popularity END DESC NULLS LAST,
                 p.title_search, p.artist_search, p.track_id
    """, {"term": term, "within": within, "track_mode": mode == "Track", "limit": limit, "offset": offset})


def tempo_targets(tracks, steps):
    if len(tracks) == 1:
        bpm = tracks[0].bpm
        centers = (bpm * 0.97, bpm, bpm * 1.03)
    else:
        start, target = tracks
        _, factor, _ = tempo_alignment(start.bpm, target.bpm)
        destination = target.bpm * factor
        centers = tuple(start.bpm * (destination / start.bpm) ** (step / steps) for step in range(steps + 1))
    return sorted({round(bpm * factor, 2) for bpm in centers for factor in (0.5, 1, 2)
                   if 40 <= bpm * factor <= 250})


def related_genres(tracks):
    groups = discovery_genres(tracks)
    tags, families = genre_profile(tuple(genre for group in groups for genre in group))
    matches = []
    for row in db.genres():
        names, styles = genre_profile((row["genre_name"],))
        if tags & names or families & styles:
            matches.append(row["genre_id"])
    return matches


def candidates(tracks, *, steps=1, exclude=(), recent=False):
    targets = tempo_targets(tracks, steps)
    genres = related_genres(tracks)
    condition = """
        AND NOT (f.track_id = ANY(%(exclude)s::bigint[]))
        AND NOT EXISTS (SELECT FROM recent_tracks AS r WHERE r.track_id = f.track_id)
        AND (NOT pool.by_genre OR EXISTS (
            SELECT FROM track_genre AS g
            WHERE g.track_id = f.track_id AND g.genre_id = ANY(%(genres)s::integer[])))
    """
    return db.fetch(f"""
        WITH recent_tracks AS MATERIALIZED (
            SELECT DISTINCT st.track_id FROM set_track AS st JOIN (
                SELECT set_id FROM dj_set WHERE status = 'COMPLETED' AND %(recent)s::boolean
                ORDER BY performed_at DESC, set_id DESC LIMIT 3
            ) AS s USING (set_id)
        ),
        candidate_ids AS (
            SELECT DISTINCT nearest.track_id
            FROM unnest(%(targets)s::double precision[]) AS wanted(bpm)
            CROSS JOIN (VALUES (false), (true)) AS pool(by_genre)
            CROSS JOIN LATERAL (
                (SELECT f.track_id FROM audio_feature AS f JOIN local_recording AS l USING (track_id)
                 WHERE f.tempo_bpm >= wanted.bpm * 0.88 AND f.tempo_bpm < wanted.bpm {condition}
                 ORDER BY f.tempo_bpm DESC, l.popularity DESC NULLS LAST, f.track_id LIMIT 24)
                UNION ALL
                (SELECT f.track_id FROM audio_feature AS f JOIN local_recording AS l USING (track_id)
                 WHERE f.tempo_bpm >= wanted.bpm AND f.tempo_bpm <= wanted.bpm * 1.12 {condition}
                 ORDER BY f.tempo_bpm, l.popularity DESC NULLS LAST, f.track_id LIMIT 24)
            ) AS nearest
            WHERE NOT pool.by_genre OR cardinality(%(genres)s::integer[]) > 0
        ),
        candidates AS (
            SELECT DISTINCT ON (l.title_search, l.artist_search) l.track_id
            FROM candidate_ids JOIN local_recording AS l USING (track_id)
            WHERE NOT EXISTS (
                SELECT FROM local_recording AS e
                WHERE e.track_id = ANY(%(exclude)s::bigint[])
                  AND (e.title_search, e.artist_search) = (l.title_search, l.artist_search))
            ORDER BY l.title_search, l.artist_search, l.popularity DESC NULLS LAST, l.track_id
        )
        SELECT {TRACK_FIELDS}
        {TRACK_FROM} JOIN candidates USING (track_id)
    """, {"targets": targets, "genres": genres, "recent": recent,
          "exclude": [*(track.id for track in tracks), *exclude]})
