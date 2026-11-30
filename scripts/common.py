from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from psycopg import Connection, sql


CATALOG_TABLES = ("artist", "genre", "track", "track_genre", "audio_feature")
SET_TABLES = ("dj_set", "set_track", "transition")


def owner_dsn(parser: argparse.ArgumentParser, dsn: str | None) -> str:
    value = dsn or os.environ.get("SETFLOW_OWNER_DSN")
    if not value:
        parser.error("set SETFLOW_OWNER_DSN or pass --dsn")
    return value


def count_rows(connection: Connection, tables: tuple[str, ...]) -> dict[str, int]:
    counts = {}
    for table in tables:
        statement = sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
        counts[table] = connection.execute(statement).fetchone()[0]
    return counts


def require_empty(connection: Connection, tables: tuple[str, ...]) -> None:
    names = sql.SQL(", ").join(map(sql.Identifier, tables))
    connection.execute(sql.SQL("LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE").format(names))
    for table in tables:
        statement = sql.SQL("SELECT EXISTS (SELECT 1 FROM {})").format(sql.Identifier(table))
        if connection.execute(statement).fetchone()[0]:
            raise ValueError(f"{table} already has rows. Use a fresh database for this load.")


def insert_set(connection: Connection, name: str, tracks: list[int], *,
               performed_at=None, ratings: list[int | None] | None = None) -> int:
    set_id = connection.execute("SELECT create_draft(%s)", (name,)).fetchone()[0]
    connection.execute(
        "SELECT replace_draft_tracks(%s, %s::bigint[], %s::bigint[])",
        (set_id, [], tracks),
    )
    if performed_at is not None:
        connection.execute(
            "SELECT finalize_set(%s, %s, %s::smallint[])",
            (set_id, performed_at, ratings),
        )
    return set_id


def write_manifest(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temp_path = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            stream.close()
            temp_path.replace(path)
        finally:
            temp_path.unlink(missing_ok=True)
