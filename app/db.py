"""Keep Streamlit's reads and writes on the PostgreSQL query and function contracts."""

import os
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

QUERY_DIR = Path(__file__).resolve().parents[1] / "database" / "queries"


def connect():
    return psycopg.connect(os.getenv("SETFLOW_DSN", ""), row_factory=dict_row, connect_timeout=4)


def fetch(sql, params=None):
    with connect() as connection:
        return connection.execute(sql, params).fetchall()


@lru_cache
def query_text(name):
    return (QUERY_DIR / f"{name}.sql").read_text(encoding="utf-8")


def query(name, **params):
    return fetch(query_text(name), params)


def genres():
    return fetch("SELECT genre_id, genre_name FROM genre ORDER BY genre_name, genre_id")


def working_sets():
    return fetch("""
        SELECT s.set_id, s.set_name, s.status, s.venue, s.performed_at,
               (SELECT COUNT(*) FROM set_track AS st WHERE st.set_id = s.set_id) AS track_count
        FROM (
            SELECT set_id, set_name, status, venue, performed_at FROM dj_set WHERE status = 'DRAFT'
            UNION ALL
            (SELECT set_id, set_name, status, venue, performed_at
             FROM dj_set WHERE status = 'COMPLETED'
             ORDER BY performed_at DESC, set_id DESC LIMIT 25)
        ) AS s
        ORDER BY (s.status = 'DRAFT') DESC, s.performed_at DESC NULLS LAST, s.set_id DESC
    """)


def find_completed_sets(name):
    return fetch("""
        SELECT set_id, set_name, status, venue, performed_at
        FROM dj_set
        WHERE status = 'COMPLETED' AND strpos(lower(set_name), lower(%s)) > 0
        ORDER BY performed_at DESC, set_id DESC LIMIT 40
    """, (name,))


def anchor(track_id):
    rows = fetch("""
        SELECT t.track_id, t.title, a.artist_name, f.tempo_bpm, f.energy,
               (f.feature_vector IS NOT NULL) AS has_vector
        FROM track AS t
        JOIN artist AS a ON a.artist_id = t.artist_id
        LEFT JOIN audio_feature AS f ON f.track_id = t.track_id
        WHERE t.track_id = %s
    """, (track_id,))
    return rows[0] if rows else None


def create_draft(name, venue):
    with connect() as connection:
        return connection.execute(
            "SELECT create_draft(%s, %s) AS set_id", (name, venue)
        ).fetchone()["set_id"]


def replace_draft_tracks(set_id, expected_track_ids, track_ids):
    with connect() as connection:
        _apply_order(connection, set_id, expected_track_ids, track_ids)


def _apply_order(connection, set_id, expected_track_ids, track_ids):
    connection.execute(
        "SELECT replace_draft_tracks(%s, %s::bigint[], %s::bigint[])",
        (set_id, list(expected_track_ids), list(track_ids)),
    )


def complete_set(set_id, expected_track_ids):
    with connect() as connection:
        # A matching order takes the parent lock without changing any draft rows.
        _apply_order(connection, set_id, expected_track_ids, expected_track_ids)
        connection.execute(
            "SELECT finalize_set(%s, %s, NULL::smallint[])", (set_id, datetime.now(UTC))
        )


def write_error(error):
    if error.sqlstate == "23505":
        return "This track is already in the draft."
    if error.sqlstate == "23503":
        return "A selected track or set no longer exists. Reload the page and try again."
    if error.sqlstate in {"40P01", "40001"}:
        return "Another edit was saved at the same time. Review the current order and try again."
    if error.sqlstate in {"P0001", "22023", "23514", "55000"}:
        return error.diag.message_primary or "PostgreSQL rejected the edit."
    return "SetFlow could not save this change. Check the database connection and try again."
