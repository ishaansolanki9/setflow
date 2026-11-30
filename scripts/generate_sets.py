from __future__ import annotations

import argparse
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from random import Random

import psycopg
from psycopg import Connection
from psycopg.rows import dict_row

from .common import CATALOG_TABLES, SET_TABLES, count_rows, insert_set, owner_dsn, require_empty, write_manifest
from .fixture import DEMO_AS_OF, DEMO_DRAFT_NAME


DEFAULT_SEED = 3412026
START_DATE = datetime(2025, 1, 1, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)
SET_LENGTHS = (8, 12)
TEMPO_BANDS = (10, 20, 40)
CROSS_GENRE_FREQUENCY = 0.22
POPULAR_ANCHOR_FREQUENCY = 0.35
POPULAR_ANCHORS_PER_GROUP = 24
RECENT_QUERY = Path(__file__).resolve().parents[1] / "database" / "queries" / "q2_recent.sql"


@dataclass(frozen=True)
class Candidate:
    track_id: int
    source_id: int
    tempo: float
    root_genres: tuple[int, ...]


class TempoPool:
    def __init__(self, tracks: list[Candidate]):
        self.tracks = sorted(tracks, key=lambda track: (track.tempo, track.source_id))
        self.tempos = [track.tempo for track in self.tracks]

    def near(self, tempo: float, width: float) -> list[Candidate]:
        lo = bisect_left(self.tempos, tempo - width)
        hi = bisect_right(self.tempos, tempo + width)
        return self.tracks[lo:hi]


def fetch_candidates(connection: Connection) -> list[Candidate]:
    statement = """
        SELECT t.track_id, t.source_track_id, f.tempo_bpm, ARRAY(
            SELECT g.genre_id
            FROM track_genre tg
            JOIN genre g ON g.genre_id = tg.genre_id
            WHERE tg.track_id = t.track_id AND g.parent_genre_id IS NULL
            ORDER BY g.genre_id
        ) AS top_genres
        FROM track t JOIN audio_feature f ON f.track_id = t.track_id
        WHERE f.feature_vector IS NOT NULL
        ORDER BY t.source_track_id
    """
    return [Candidate(track_id, source_id, tempo, tuple(genres))
            for track_id, source_id, tempo, genres in connection.execute(statement)]


class History:
    def __init__(self, candidates: list[Candidate], seed: int):
        if len(candidates) < SET_LENGTHS[1]:
            raise ValueError(f"History generation needs at least {SET_LENGTHS[1]} complete feature vectors.")
        self.random = Random(seed)
        groups = defaultdict(list)
        for candidate in candidates:
            for genre in candidate.root_genres:
                groups[genre].append(candidate)
        eligible = {genre: pool for genre, pool in sorted(groups.items()) if len(pool) >= SET_LENGTHS[1]}
        self.genres = tuple(eligible) or (None,)
        eligible[None] = candidates
        self.pools = {genre: TempoPool(pool) for genre, pool in eligible.items()}
        self.anchor_pools = {
            genre: self.random.sample(eligible[genre], min(POPULAR_ANCHORS_PER_GROUP, len(eligible[genre])))
            for genre in self.genres
        }
        self.widened_sets = 0
        self.cross_genre_sets = 0

    def next_set(self) -> tuple[list[Candidate], list[int]]:
        genre = self.random.choice(self.genres)
        pool = self.pools[genre]
        anchors = self.anchor_pools[genre] if self.random.random() < POPULAR_ANCHOR_FREQUENCY else pool.tracks
        anchor = self.random.choice(anchors)
        remaining = self.random.randint(*SET_LENGTHS) - 1
        outsider = None
        if genre is not None and self.random.random() < CROSS_GENRE_FREQUENCY:
            outsiders = [track for track in self.pools[None].near(anchor.tempo, 15) if genre not in track.root_genres]
            if outsiders:
                outsider = self.random.choice(outsiders)
                remaining -= 1
        centered = [track for track in pool.near(anchor.tempo, TEMPO_BANDS[0]) if track != anchor]
        if len(centered) < remaining:
            self.widened_sets += 1
            for width in TEMPO_BANDS[1:]:
                centered = [track for track in pool.near(anchor.tempo, width) if track != anchor]
                if len(centered) >= remaining:
                    break
            else:
                centered = [track for track in pool.tracks if track != anchor]
        order = [anchor, *self.random.sample(centered, remaining)]
        if outsider is not None:
            order.insert(self.random.randrange(1, len(order) + 1), outsider)
            self.cross_genre_sets += 1
        ratings = [self.rate(left, right) for left, right in zip(order, order[1:])]
        return order, ratings

    def rate(self, left: Candidate, right: Candidate) -> int:
        tempo_penalty = min(3, int(abs(left.tempo - right.tempo) // 8))
        share_genre = any(genre in right.root_genres for genre in left.root_genres)
        score = 5 - tempo_penalty - int(not share_genre) + self.random.choice((-1, 0, 0, 1))
        return max(1, min(5, score))


def seed_demo(connection: Connection, candidates: list[Candidate], as_of: datetime) -> dict:
    params = {
        "genre_id": 15, "min_bpm": 122, "max_bpm": 128, "min_energy": .70, "max_energy": None,
        "title": None, "artist": None, "as_of": as_of, "limit": 10000,
    }
    with connection.cursor(row_factory=dict_row) as cursor:
        results = cursor.execute(RECENT_QUERY.read_text(encoding="utf-8"), params).fetchall()
    featured_ids = {candidate.track_id for candidate in candidates}
    featured = [row for row in results if row["track_id"] in featured_ids]
    if len(featured) < 12:
        raise ValueError("The real demo needs two draft tracks plus ten eligible Electronics candidates.")
    featured.sort(key=lambda row: (abs(row["tempo_bpm"] - 125), row["source_track_id"]))
    tracks = featured[:2]
    set_id = insert_set(connection, DEMO_DRAFT_NAME, [track["track_id"] for track in tracks])
    return {
        "set_id": set_id,
        "name": DEMO_DRAFT_NAME,
        "tracks": [{key: track[key] for key in ("track_id", "source_track_id", "title", "artist_name")} for track in tracks],
        "remaining_hybrid_candidates": len(featured) - len(tracks),
    }


def generate_history(connection: Connection, count: int, seed: int, *, demo_draft: bool = False) -> dict:
    require_empty(connection, SET_TABLES)
    candidates = fetch_candidates(connection)
    history = History(candidates, seed)
    for index in range(count):
        order, ratings = history.next_set()
        insert_set(
            connection, f"Simulated Set {index + 1:05d}", [track.track_id for track in order],
            performed_at=START_DATE + index * HOUR, ratings=ratings,
        )

    as_of = max(DEMO_AS_OF, START_DATE + count * HOUR)
    cohort = [(track.source_id, track.tempo, track.root_genres) for track in candidates]
    manifest = {
        "history": "Simulated DJ sets and transition ratings",
        "seed": seed,
        "generator_parameters": {
            "sets": count,
            "track_count_range": SET_LENGTHS,
            "tempo_bands_bpm": TEMPO_BANDS,
            "widened_music_sets": history.widened_sets,
            "cross_genre_chance": CROSS_GENRE_FREQUENCY,
            "cross_genre_sets": history.cross_genre_sets,
            "popular_anchor_chance": POPULAR_ANCHOR_FREQUENCY,
            "popular_anchors_per_group": POPULAR_ANCHORS_PER_GROUP,
            "start": START_DATE.isoformat(),
            "interval_hours": 1,
        },
        "demo_as_of": as_of.isoformat(),
        "candidate_count": len(candidates),
        "candidate_input_sha256": hashlib.sha256(json.dumps(cohort, separators=(",", ":")).encode()).hexdigest(),
    }
    if demo_draft:
        manifest["demo_draft"] = seed_demo(connection, candidates, as_of)
    manifest["counts"] = count_rows(connection, CATALOG_TABLES + SET_TABLES)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate deterministic SetFlow history in an empty set profile.")
    parser.add_argument("--count", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--demo-draft", action="store_true", help="Also create a real-data Warehouse Warmup draft.")
    parser.add_argument("--dsn", help="Owner connection string. Defaults to SETFLOW_OWNER_DSN.")
    parser.add_argument("--manifest", type=Path)
    args = parser.parse_args()
    if args.count <= 0:
        parser.error("--count must be positive")
    dsn = owner_dsn(parser, args.dsn)
    manifest_path = args.manifest or Path(f".local/generated-history-{args.count}.json")
    print(f"Generating {args.count:,} completed sets with seed {args.seed}", flush=True)
    try:
        with psycopg.connect(dsn) as connection:
            manifest = generate_history(connection, args.count, args.seed, demo_draft=args.demo_draft)
        write_manifest(manifest_path, manifest)
    except (OSError, OverflowError, ValueError, psycopg.Error) as error:
        parser.exit(1, f"Set generation failed: {error}\n")
    print(json.dumps(manifest, indent=2, ensure_ascii=False))
    print(f"Manifest written to {manifest_path}")


if __name__ == "__main__":
    main()
