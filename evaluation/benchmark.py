"""Run reproducible SetFlow experiments and save the measured plans and timings."""

import argparse
import csv
from datetime import datetime, timezone
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import platform
import random
from statistics import median
from time import perf_counter

import psycopg
from psycopg.rows import dict_row


DATABASE = Path(__file__).resolve().parents[1] / "database"
AS_OF = datetime(2026, 11, 30, tzinfo=timezone.utc)
RANDOM_SEED = 3412026
WARMUPS = 5


@lru_cache
def query(name):
    return (DATABASE / "queries" / f"{name}.sql").read_text(encoding="utf-8").strip().rstrip(";")


def library(genre_id, min_bpm, max_bpm, min_energy, limit=50):
    return dict(title=None, artist=None, genre_id=genre_id, min_bpm=min_bpm, max_bpm=max_bpm,
                min_energy=min_energy, max_energy=None, limit=limit)


def execute(connection, statement, params):
    return connection.execute(statement, params, prepare=False).fetchall()


def track_ids(rows):
    return [row["track_id"] for row in rows]


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, default=str) + "\n", encoding="utf-8")


def plan_nodes(node):
    yield node
    for child in node.get("Plans", []):
        yield from plan_nodes(child)


class Benchmark:
    def __init__(self, connection, output, repetitions):
        self.connection = connection
        self.output = output
        self.repetitions = repetitions
        self.timings = []
        self.results = []

    def sample(self, configuration, cases, index=None):
        timings = {label: [] for label in cases}
        rng = random.Random(RANDOM_SEED)
        order = list(cases)
        for repetition in range(-WARMUPS, self.repetitions):
            rng.shuffle(order)
            for label in order:
                name, params = cases[label]
                started = perf_counter()
                rows = execute(self.connection, query(name), params)
                elapsed = (perf_counter() - started) * 1_000
                if repetition >= 0:
                    timings[label].append(elapsed)
                    self.timings.append([configuration, label, repetition + 1, elapsed, len(rows)])

        results = {}
        for label, (name, params) in cases.items():
            statement = query(name)
            rows = execute(self.connection, statement, params)
            explained = execute(self.connection, "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + statement,
                                params)[0]["QUERY PLAN"][0]
            filename = f"{configuration}-{label}.plan.json"
            write_json(self.output / filename, explained)
            sample = timings[label]
            results[label] = rows
            nodes = list(plan_nodes(explained["Plan"]))
            self.results.append({
                "configuration": configuration, "case": label, "query": name, "parameters": params,
                "rows": len(rows), "result_track_ids": track_ids(rows), "samples": len(sample),
                "median_ms": median(sample), "p95_ms": sorted(sample)[math.ceil(0.95 * len(sample)) - 1],
                "execution_ms": explained["Execution Time"], "planning_ms": explained["Planning Time"],
                "shared_hit_blocks": explained["Plan"].get("Shared Hit Blocks", 0),
                "shared_read_blocks": explained["Plan"].get("Shared Read Blocks", 0),
                "plan": filename, "index": index,
                "plan_indexes": sorted({node["Index Name"] for node in nodes if "Index Name" in node}),
                "scans_and_joins": [node["Node Type"] for node in nodes
                                    if "Scan" in node["Node Type"] or "Join" in node["Node Type"]],
            })
        return results

    def add_index(self, filename):
        index_sql = (DATABASE / "indexes" / f"{filename}.sql").read_text(encoding="utf-8")
        listing = "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'"
        before = {row["indexname"] for row in self.connection.execute(listing)}
        started = perf_counter()
        self.connection.execute(index_sql)
        build_ms = (perf_counter() - started) * 1_000
        added = {row["indexname"] for row in self.connection.execute(listing)} - before
        if len(added) != 1:
            raise RuntimeError(f"Expected one newly built index from {filename}. Use a clean benchmark database.")
        name = added.pop()
        byte_count = self.connection.execute("SELECT pg_relation_size(%s::regclass) AS bytes", (name,)).fetchone()
        return dict(name=name, bytes=byte_count["bytes"], build_ms=build_ms, definition=index_sql.strip())

    def write(self, details):
        write_json(self.output / "summary.json", {**details, "results": self.results})
        with (self.output / "timings.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["configuration", "case", "rep", "client_ms", "rows"])
            writer.writerows(self.timings)


def library_cases(benchmark, index_names=("library_genre",)):
    cases = {label: ("q1_library", library(gid, 115, 135, 0.55))
             for label, gid in (("house", 182), ("electronic", 15))}
    counts = {label: len(execute(benchmark.connection, query(name), {**params, "limit": 1_000_000}))
              for label, (name, params) in cases.items()}
    if not all(counts.values()):
        raise RuntimeError("The library cases require the FMA catalog.")
    baseline = benchmark.sample("baseline", cases)
    for filename in index_names:
        with benchmark.connection.transaction(force_rollback=True):
            index = benchmark.add_index(filename)
            label = "genre_index" if filename == "library_genre" else filename
            indexed = benchmark.sample(label, cases, index)
        for case in cases:
            if track_ids(baseline[case]) != track_ids(indexed[case]):
                raise RuntimeError(f"The result IDs or result order changed for {case} with {filename}.")
    for row in benchmark.results:
        row["eligible_count"] = counts[row["case"]]


def retrieval_cases(benchmark):
    cases = {}
    constraints = {}
    for label, genre, low, high, min_energy, recency in (
        ("narrow", 15, 122, 128, 0.70, False),
        ("broad", 15, 115, 135, 0.55, False),
        ("recent", 182, 115, 135, 0.55, True),
    ):
        anchor = benchmark.connection.execute("""
            SELECT af.track_id FROM audio_feature AS af JOIN track AS t USING (track_id)
            JOIN track_genre AS tg USING (track_id)
            WHERE tg.genre_id = %s AND af.tempo_bpm BETWEEN %s AND %s AND af.energy >= %s
              AND af.feature_vector IS NOT NULL
            ORDER BY t.source_track_id LIMIT 1
            """, (genre, low, high, min_energy)).fetchone()
        if anchor is None:
            raise RuntimeError(f"No vector anchor qualifies for case {label}.")
        base = dict(anchor_id=anchor["track_id"], set_id=None, limit=10)
        scoped = dict(**base, genre_id=genre, min_bpm=low, max_bpm=high, min_energy=min_energy,
                      max_energy=None, exclude_recent=recency, as_of=AS_OF)
        for mode in ("structured", "similarity", "hybrid"):
            cases[f"{label}_{mode}"] = (f"q8_{mode}", base if mode == "similarity" else scoped)
        constraints[label] = set(track_ids(execute(benchmark.connection, query("q8_structured"),
                                                   {**scoped, "limit": 1_000_000})))
    benchmark.sample("retrieval", cases)
    for row in benchmark.results:
        if row["configuration"] == "retrieval":
            task = row["case"].rsplit("_", 1)[0]
            ids = row["result_track_ids"]
            row["request_filter_pass_rate"] = sum(track in constraints[task] for track in ids) / len(ids) if ids else None
    return {label: case for label, case in cases.items() if label.endswith("_similarity")}


def hnsw_cases(benchmark, cases):
    inputs = {}
    for label, (_, params) in cases.items():
        anchor = benchmark.connection.execute(
            "SELECT feature_vector::text AS vector FROM audio_feature WHERE track_id = %s", (params["anchor_id"],),
        ).fetchone()["vector"]
        inputs[label] = ("q8_hnsw", {**params, "anchor_vector": anchor})
    exact = {label: execute(benchmark.connection, query(name), {**params, "limit": 11})
             for label, (name, params) in cases.items()}
    benchmark.sample("exact_vector", inputs)
    with benchmark.connection.transaction(force_rollback=True):
        index = benchmark.add_index("vector_hnsw")
        approximate = benchmark.sample("hnsw", inputs, index)
        ef_search = benchmark.connection.execute("SHOW hnsw.ef_search").fetchone()["hnsw.ef_search"]
    for row in benchmark.results:
        if row["configuration"] == "hnsw":
            label = row["case"]
            neighbors = exact[label]
            truth = set(track_ids(neighbors[:10]))
            row["recall_at_10"] = len(truth & set(track_ids(approximate[label]))) / len(truth) if truth else None
            row["ef_search"] = ef_search
            row["cutoff_tie"] = len(neighbors) == 11 and neighbors[9]["distance"] == neighbors[10]["distance"]
            row["used_hnsw"] = index["name"] in row["plan_indexes"]


def history_cases(benchmark):
    cases = {"recent": ("q2_recent", {**library(15, 122, 128, 0.70), "as_of": AS_OF}),
             "never_played": ("q7_never_played", {"limit": 50})}
    baseline = benchmark.sample("baseline", cases)
    for label, index_name in (("recent", "history_completed"), ("never_played", "history_track")):
        with benchmark.connection.transaction(force_rollback=True):
            index = benchmark.add_index(index_name)
            indexed = benchmark.sample(index_name, {label: cases[label]}, index)
        if track_ids(baseline[label]) != track_ids(indexed[label]):
            raise RuntimeError(f"The result IDs or result order changed for {label}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=os.environ.get("SETFLOW_OWNER_DSN"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--suite", choices=("core", "all", "history", "bpm"), default="core")
    parser.add_argument("--repetitions", type=int, default=30)
    args = parser.parse_args()
    if not args.dsn or args.repetitions < 1:
        parser.error("Set SETFLOW_OWNER_DSN or --dsn and use a positive repetition count.")
    args.output.mkdir(parents=True, exist_ok=True)
    with psycopg.connect(args.dsn, autocommit=True, row_factory=dict_row) as connection:
        connection.execute("ANALYZE")
        details = {
            "system": platform.platform(), "machine": platform.machine(),
            "postgresql": connection.info.parameter_status("server_version"),
            "pgvector": connection.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'").fetchone()["extversion"],
            "seed": RANDOM_SEED, "warmups": WARMUPS,
            "counts": connection.execute("""
                SELECT (SELECT count(*) FROM track) AS tracks, (SELECT count(*) FROM audio_feature) AS features,
                    (SELECT count(*) FROM dj_set) AS sets, (SELECT count(*) FROM set_track) AS set_entries,
                    (SELECT count(*) FROM transition) AS transitions
                """).fetchone(),
        }
        benchmark = Benchmark(connection, args.output, args.repetitions)
        if args.suite == "history":
            history_cases(benchmark)
        elif args.suite == "bpm":
            library_cases(benchmark, ("audio_tempo", "audio_tempo_energy"))
        else:
            library_cases(benchmark)
            anchors = retrieval_cases(benchmark)
            if args.suite == "all":
                hnsw_cases(benchmark, anchors)
        benchmark.write(details)
    print(f"Wrote {len(benchmark.results)} configurations/cases to {args.output}")


if __name__ == "__main__":
    main()
