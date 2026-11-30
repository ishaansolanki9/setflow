"""Check all workloads and lifecycle rules on a disposable fixture database."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os
from pathlib import Path
from time import monotonic, sleep

import psycopg
from psycopg.rows import dict_row


ROOT = Path(__file__).resolve().parents[1]
AS_OF = datetime(2026, 11, 30, tzinfo=timezone.utc)


def workload(connection, name, **bindings):
    query = (ROOT / "database" / "queries" / f"{name}.sql").read_text(encoding="utf-8")
    return connection.execute(query, bindings).fetchall()


def reject(connection, sql, args, state):
    try:
        with connection.transaction():
            connection.execute(sql, args)
    except psycopg.Error as error:
        assert error.sqlstate == state, (error.sqlstate, str(error))
    else:
        raise AssertionError(f"Expected PostgreSQL error {state}")


def get_order(connection, set_id):
    rows = connection.execute("SELECT track_id FROM set_track WHERE set_id = %s ORDER BY position", (set_id,))
    return [row["track_id"] for row in rows]


def create(connection, name):
    return connection.execute("SELECT create_draft(%s) AS set_id", (name,)).fetchone()["set_id"]


def replace(connection, set_id, expected, updated):
    connection.execute("SELECT replace_draft_tracks(%s, %s::bigint[], %s::bigint[])", (set_id, expected, updated))


def save(connection, set_id, when=AS_OF):
    connection.execute("SELECT finalize_set(%s, %s)", (set_id, when))


def check_queries(connection):
    draft = connection.execute("SELECT set_id FROM dj_set WHERE set_name = 'Warehouse Warmup' ORDER BY set_id LIMIT 1")
    set_id = draft.fetchone()["set_id"]
    ordered = get_order(connection, set_id)
    filters = dict(title=None, artist=None, genre_id=15, min_bpm=122, max_bpm=128,
                   min_energy=0.70, max_energy=None, limit=1_000)
    library = workload(connection, "q1_library", **filters)
    assert library and len({r["track_id"] for r in library}) == len(library)
    assert all(122 <= r["tempo_bpm"] <= 128 and r["energy"] >= 0.70 for r in library)
    recent = workload(connection, "q2_recent", **filters, as_of=AS_OF)
    recency_ids = connection.execute("""
        SELECT ARRAY(SELECT DISTINCT track_id FROM set_track
           WHERE set_id IN (SELECT set_id FROM dj_set WHERE status = 'COMPLETED' AND performed_at <= %s
                            ORDER BY performed_at DESC, set_id DESC LIMIT 3)) AS ids
        """, (AS_OF,)).fetchone()["ids"]
    assert [r["track_id"] for r in recent] == [r["track_id"] for r in library if r["track_id"] not in recency_ids]
    assert workload(connection, "q3_most_played", limit=10)
    assert [r["track_id"] for r in workload(connection, "q4_progression", set_id=set_id)] == ordered
    assert workload(connection, "q5_pairs", limit=10)
    assert workload(connection, "q6_genre_ratings", limit=10, min_ratings=1)
    never = workload(connection, "q7_never_played", limit=1_000)
    assert {r["title"] for r in never} >= {"Window Seat", "Quiet Relay"}
    assert "Late Platform" in {r["title"] for r in recent}, "The higher set ID must win the cutoff tie"
    base = dict(anchor_id=ordered[-1], set_id=set_id, limit=10)
    constrained = {k: v for k, v in filters.items() if k not in {"title", "artist", "limit"}}
    for mode in ("structured", "similarity", "hybrid"):
        params = base if mode == "similarity" else {**base, **constrained, "exclude_recent": True, "as_of": AS_OF}
        results = workload(connection, f"q8_{mode}", **params)
        tracks = {r["track_id"] for r in results}
        assert tracks and not tracks.intersection(ordered), mode
        if mode != "similarity":
            assert tracks <= {r["track_id"] for r in recent}, mode
    return ordered


def check_transactions(app, owner, order):
    reject(app, "INSERT INTO dj_set (set_name) VALUES ('direct write')", (), "42501")
    with app.transaction(force_rollback=True):
        draft = create(app, "Rollback check")
        replace(app, draft, [], order)
        replace(app, draft, order, order[::-1])
        reject(app, "SELECT replace_draft_tracks(%s, %s::bigint[], %s::bigint[])",
               (draft, order, order), "40001")
        reject(app, "SELECT replace_draft_tracks(%s, %s::bigint[], %s::bigint[])",
               (draft, order[::-1], [order[0], 999_999_999]), "23503")
        reject(app, "SELECT replace_draft_tracks(%s, %s::bigint[], %s::bigint[])",
               (draft, order[::-1], [order[0], order[0]]), "23505")
        assert get_order(app, draft) == order[::-1]
        save(app, draft)
        assert app.execute("SELECT count(*) AS n FROM transition WHERE set_id = %s", (draft,)).fetchone()["n"] == len(order) - 1
        reject(app, "SELECT replace_draft_tracks(%s, %s::bigint[], %s::bigint[])",
               (draft, order[::-1], order), "55000")

    with owner.transaction(force_rollback=True):
        reject(owner, "INSERT INTO dj_set (set_name, status, performed_at) VALUES ('bypass','COMPLETED',%s)",
               (AS_OF,), "23514")
        draft = create(owner, "Constraints check")
        reject(owner, "SELECT finalize_set(%s, %s)", (draft, AS_OF), "23514")
        owner.execute("INSERT INTO set_track (set_id, position, track_id) VALUES (%s, 1, %s), (%s, 3, %s)",
                      (draft, order[0], draft, order[1]))
        reject(owner, "SELECT finalize_set(%s, %s)", (draft, AS_OF), "23514")
        reject(owner, "INSERT INTO transition (set_id, from_position, rating) VALUES (%s, 1, 4)", (draft,), "23503")
        reject(owner, "INSERT INTO transition (set_id, from_position, rating) VALUES (%s, 1, 9)", (draft,), "23514")


def check_concurrency(app, owner, order):
    # This committed set is confined to a disposable fixture database.
    draft = create(app, "Concurrency check")
    replace(app, draft, [], order)

    with psycopg.connect(os.environ["SETFLOW_DSN"], autocommit=True, row_factory=dict_row) as contender:
        contender.execute("SET lock_timeout = '8s'")
        pid = contender.info.backend_pid
        with ThreadPoolExecutor(max_workers=1) as pool:
            with app.transaction():
                save(app, draft, datetime(2099, 1, 1, tzinfo=timezone.utc))
                future = pool.submit(reject, contender,
                                     "SELECT replace_draft_tracks(%s, %s::bigint[], %s::bigint[])",
                                     (draft, order, order[::-1]), "55000")
                deadline = monotonic() + 5
                blocked = False
                while monotonic() < deadline and not future.done():
                    state = owner.execute("SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s", (pid,)).fetchone()
                    if state["wait_event_type"] == "Lock":
                        blocked = True
                        break
                    sleep(0.02)
                assert blocked, "Competing draft edit did not wait for finalization"
            future.result(timeout=8)
    assert get_order(app, draft) == order
    reject(owner, "DELETE FROM set_track WHERE set_id = %s", (draft,), "55000")


def main():
    with (psycopg.connect(os.environ["SETFLOW_DSN"], autocommit=True, row_factory=dict_row) as app,
          psycopg.connect(os.environ["SETFLOW_OWNER_DSN"], autocommit=True, row_factory=dict_row) as owner):
        if not app.info.dbname.startswith("setflow_qa"):
            raise RuntimeError("Use a disposable setflow_qa profile for this test.")
        order = check_queries(app)
        check_transactions(app, owner, order)
        historical_set = owner.execute(
            "SELECT set_id FROM dj_set WHERE status = 'COMPLETED' ORDER BY set_id LIMIT 1"
        ).fetchone()["set_id"]
        check_concurrency(app, owner, get_order(app, historical_set)[:2])
    print("All eight workloads, app permissions, rollback, constraints, and concurrent completion passed.")


if __name__ == "__main__":
    main()
