from __future__ import annotations

import argparse
import ast
from collections import Counter
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from http.client import HTTPException
from io import TextIOWrapper
import json
import math
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import psycopg
from psycopg import Connection

from .archive import DEFAULT_ARCHIVE, FMA_SHA1, FMA_URL, fetch_archive
from .common import CATALOG_TABLES, SET_TABLES, count_rows, insert_set, owner_dsn, require_empty, write_manifest
from . import fixture


FEATURE_NAMES = (
    "tempo", "energy", "danceability", "acousticness", "instrumentalness", "liveness", "speechiness", "valence",
)
TRACK_COLUMNS = (
    ("artist", "id"), ("artist", "name"), ("track", "title"), ("track", "duration"),
    ("track", "genres"), ("track", "genres_all"),
)
FEATURE_COLUMNS = tuple(("echonest", "audio_features", name) for name in FEATURE_NAMES)
METADATA_ONLY_LIMIT = 1000

FeatureValues = tuple[float | None, ...]
Genre = tuple[int, str, int | None]


@dataclass(frozen=True)
class Track:
    source_id: int
    artist_id: int
    artist_name: str
    title: str
    duration_seconds: int
    direct_genres: frozenset[int]
    genres: frozenset[int]


@dataclass
class Catalog:
    genres: list[Genre]
    tracks: list[Track]
    features: dict[int, FeatureValues]
    quality: Counter[str]


def archive_member(archive: ZipFile, name: str) -> TextIOWrapper:
    return TextIOWrapper(archive.open(f"fma_metadata/{name}"), encoding="utf-8-sig", newline="")


def select_columns(source: TextIOWrapper, levels: int, names: tuple[tuple[str, ...], ...]):
    reader = csv.reader(source)
    header = list(zip(*(next(reader) for _ in range(levels)), strict=True))
    index_header = next(reader)
    if not index_header or index_header[0] != "track_id":
        raise ValueError("Expected track_id as the CSV row index.")
    positions = [header.index(name) for name in names]
    for row in reader:
        if len(row) != len(header):
            raise ValueError(f"Malformed row ending at CSV line {reader.line_num}.")
        yield row[0], tuple(row[index] for index in positions)


def validate_genres(genres: list[Genre]) -> None:
    parents = {genre_id: parent for genre_id, _, parent in genres}
    if len(parents) != len(genres) or len({name for _, name, _ in genres}) != len(genres):
        raise ValueError("FMA genres include a repeated ID or name.")
    for genre_id, name, parent in genres:
        if genre_id <= 0 or not name:
            raise ValueError(f"Invalid genre with ID {genre_id}.")
        seen = {genre_id}
        while parent is not None:
            if parent not in parents:
                raise ValueError(f"Genre {genre_id} references missing parent {parent}.")
            if parent in seen:
                raise ValueError(f"Genre {genre_id} has a cyclic parent chain.")
            seen.add(parent)
            parent = parents[parent]


def read_genres(archive: ZipFile) -> list[Genre]:
    with archive_member(archive, "genres.csv") as source:
        genres = [
            (int(row["genre_id"]), row["title"].strip(), int(row["parent"]) or None)
            for row in csv.DictReader(source)
        ]
    validate_genres(genres)
    return sorted(genres)


def valid_source_id(raw: str, quality: Counter[str], problem: str) -> int | None:
    try:
        value = int(raw)
        if value > 0:
            return value
    except ValueError:
        pass
    quality[problem] += 1
    return None


def parse_features(raw: tuple[str, ...], quality: Counter[str]) -> FeatureValues:
    result = []
    for index, cell in enumerate(raw):
        if not cell.strip():
            quality["missing_feature_values"] += 1
            result.append(None)
            continue
        try:
            number = float(cell)
        except ValueError:
            number = math.nan
        valid_range = number > 0 if index == 0 else 0 <= number <= 1
        if math.isfinite(number) and valid_range:
            result.append(number)
        else:
            quality["invalid_feature_values"] += 1
            result.append(None)
    return tuple(result)


def read_features(archive: ZipFile, quality: Counter[str]) -> dict[int, FeatureValues]:
    features = {}
    with archive_member(archive, "echonest.csv") as source:
        for raw_id, raw_features in select_columns(source, 3, FEATURE_COLUMNS):
            source_id = valid_source_id(raw_id, quality, "invalid_feature_track_ids")
            if source_id is None:
                continue
            if source_id in features:
                quality["duplicate_feature_track_ids"] += 1
                continue
            features[source_id] = parse_features(raw_features, quality)
    return features


def parse_tags(cell: str, valid_ids: frozenset[int], quality: Counter[str]) -> frozenset[int]:
    try:
        tags = ast.literal_eval(cell) if cell.strip() else []
    except (ValueError, SyntaxError):
        tags = None
    if not isinstance(tags, list) or any(type(tag) is not int for tag in tags):
        quality["invalid_genre_lists"] += 1
        return frozenset()
    unique = frozenset(tags)
    accepted = unique & valid_ids
    quality["unresolved_genre_ids"] += len(unique - accepted)
    return accepted


def read_tracks(archive: ZipFile, genres: list[Genre], features: dict[int, FeatureValues],
                quality: Counter[str], metadata_only_limit: int | None = METADATA_ONLY_LIMIT) -> list[Track]:
    valid_genre_ids = frozenset(genre_id for genre_id, _, _ in genres)
    seen = set()
    tracks = []
    metadata_only = 0
    with archive_member(archive, "tracks.csv") as source:
        for raw_id, fields in select_columns(source, 2, TRACK_COLUMNS):
            source_id = valid_source_id(raw_id, quality, "invalid_track_ids")
            if source_id is None:
                continue
            if source_id in seen:
                quality["duplicate_track_ids"] += 1
                continue
            seen.add(source_id)
            if source_id not in features and metadata_only_limit is not None and metadata_only >= metadata_only_limit:
                continue

            raw_artist, artist_name, title, raw_duration, raw_direct, raw_expanded = fields
            artist_id = valid_source_id(raw_artist, quality, "invalid_artist_ids")
            duration = valid_source_id(raw_duration, quality, "invalid_durations")
            if artist_id is None or duration is None or not artist_name.strip() or not title.strip():
                quality["dropped_incomplete_metadata"] += 1
                continue
            direct = parse_tags(raw_direct, valid_genre_ids, quality)
            expanded = parse_tags(raw_expanded, valid_genre_ids, quality)
            tracks.append(Track(source_id, artist_id, artist_name.strip(), title.strip(), duration, direct, direct | expanded))
            if source_id not in features:
                metadata_only += 1

    quality["metadata_only_tracks"] = metadata_only
    quality["feature_tracks_excluded_by_metadata"] = len(features.keys() - {track.source_id for track in tracks})
    return sorted(tracks, key=lambda track: track.source_id)


def fma_catalog(path: Path) -> Catalog:
    csv.field_size_limit(16 * 1024 * 1024)
    quality: Counter[str] = Counter()
    with ZipFile(path) as archive:
        genres = read_genres(archive)
        features = read_features(archive, quality)
        tracks = read_tracks(archive, genres, features, quality)
    return Catalog(genres, tracks, features, quality)


def fixture_catalog() -> Catalog:
    parents = {genre_id: parent for genre_id, _, parent in fixture.GENRES}
    tracks = []
    features = {}
    for ordinal, (title, tempo, energy, tags) in enumerate(fixture.TRACKS, 1):
        artist_index = (ordinal - 1) % len(fixture.ARTISTS)
        source_id = fixture.SOURCE_TRACK_OFFSET + ordinal
        direct = frozenset(tags)
        expanded = direct | frozenset(parents[tag] for tag in direct if parents[tag] is not None)
        tracks.append(Track(source_id, 101 + artist_index, fixture.ARTISTS[artist_index], title, 164 + ordinal * 3, direct, expanded))
        if tempo is not None:
            subgroup = (
                (None,) * 6 if ordinal == fixture.PARTIAL_TRACK
                else tuple((15 + (ordinal * prime) % 70) / 100 for prime in (7, 13, 19, 23, 29, 31))
            )
            features[source_id] = (float(tempo), energy, *subgroup)
    return Catalog(list(fixture.GENRES), tracks, features, Counter(metadata_only_tracks=1))


def write_rows(connection: Connection, command: str, rows) -> None:
    with connection.cursor() as cursor, cursor.copy(command) as copy:
        for row in rows:
            copy.write_row(row)


def vector_for(values: FeatureValues, tempo_min: float, tempo_max: float) -> str | None:
    if any(value is None for value in values):
        return None
    tempo, *remaining = values
    scaled = (tempo - tempo_min) / (tempo_max - tempo_min) if tempo_max > tempo_min else 0.0
    coordinates = (scaled, *remaining)
    if not any(coordinates):
        return None
    return json.dumps(coordinates)


def load_track_rows(connection: Connection, catalog: Catalog) -> dict[int, int]:
    require_empty(connection, CATALOG_TABLES + SET_TABLES)
    artists = {}
    for track in catalog.tracks:
        name = artists.setdefault(track.artist_id, track.artist_name)
        if name != track.artist_name:
            catalog.quality["conflicting_artist_names"] += 1

    write_rows(connection, "COPY artist (artist_id, artist_name) FROM STDIN", sorted(artists.items()))
    write_rows(connection, "COPY genre (genre_id, genre_name, parent_genre_id) FROM STDIN", catalog.genres)
    write_rows(
        connection, "COPY track (source_track_id, artist_id, title, duration_seconds) FROM STDIN",
        ((track.source_id, track.artist_id, track.title, track.duration_seconds) for track in catalog.tracks),
    )
    ids = dict(connection.execute("SELECT source_track_id, track_id FROM track"))
    write_rows(
        connection, "COPY track_genre (track_id, genre_id, is_direct) FROM STDIN",
        ((ids[track.source_id], genre_id, genre_id in track.direct_genres)
         for track in catalog.tracks for genre_id in sorted(track.genres)),
    )
    return ids


def load_catalog(connection: Connection, catalog: Catalog) -> tuple[dict[int, int], dict]:
    ids = load_track_rows(connection, catalog)
    accepted_features = {
        source_id: values for source_id, values in catalog.features.items()
        if source_id in ids and any(value is not None for value in values)
    }
    complete_tempos = [values[0] for values in accepted_features.values() if None not in values]
    if not complete_tempos:
        raise ValueError("The catalog must include at least one track with complete audio features.")
    tempo_min, tempo_max = min(complete_tempos), max(complete_tempos)
    write_rows(
        connection,
        """COPY audio_feature (track_id, tempo_bpm, energy, danceability, acousticness, instrumentalness,
                               liveness, speechiness, valence, feature_vector) FROM STDIN""",
        ((ids[source_id], *values, vector_for(values, tempo_min, tempo_max))
         for source_id, values in sorted(accepted_features.items())),
    )
    manifest = {
        "data_quality": dict(catalog.quality),
        "vector_transform": {
            "version": 1,
            "fields": ("tempo_normalized", *FEATURE_NAMES[1:]),
            "tempo_min": tempo_min,
            "tempo_max": tempo_max,
        },
        "track_vectors": connection.execute("SELECT count(feature_vector) FROM audio_feature").fetchone()[0],
    }
    return ids, manifest


def seed_fixture(connection: Connection, track_ids: dict[int, int]) -> int:
    def ordinals_to_ids(order: tuple[int, ...]) -> list[int]:
        return [track_ids[fixture.SOURCE_TRACK_OFFSET + ordinal] for ordinal in order]

    for number, (day, order, ratings) in enumerate(fixture.COMPLETED_SETS, 1):
        insert_set(
            connection, f"Fixture Set {number}", ordinals_to_ids(order),
            performed_at=datetime(2025, 4, day, 21, tzinfo=timezone.utc), ratings=list(ratings),
        )
    return insert_set(connection, fixture.DEMO_DRAFT_NAME, ordinals_to_ids(fixture.DRAFT_ORDER))


def main() -> None:
    parser = argparse.ArgumentParser(description="Load a SetFlow catalog into a clean database.")
    parser.add_argument("--profile", required=True, choices=("fixture", "fma"))
    parser.add_argument("--dsn", help="Owner connection string. Defaults to SETFLOW_OWNER_DSN.")
    parser.add_argument("--archive", type=Path, default=DEFAULT_ARCHIVE)
    parser.add_argument("--manifest", type=Path)
    args = parser.parse_args()
    dsn = owner_dsn(parser, args.dsn)
    manifest_path = args.manifest or Path(f".local/{args.profile}-catalog.json")
    try:
        if args.profile == "fma":
            archive = fetch_archive(args.archive)
            print(f"Reading verified {archive}", flush=True)
            catalog = fma_catalog(archive)
            provenance = {"url": FMA_URL, "archive_sha1": FMA_SHA1, "metadata_license": "CC BY 4.0"}
        else:
            catalog = fixture_catalog()
            provenance = {"source": "Versioned synthetic fixture"}
        with psycopg.connect(dsn) as connection:
            ids, manifest = load_catalog(connection, catalog)
            if args.profile == "fixture":
                manifest["demo_draft_id"] = seed_fixture(connection, ids)
                manifest["demo_as_of"] = fixture.DEMO_AS_OF.isoformat()
            manifest.update(profile=args.profile, provenance=provenance, counts=count_rows(connection, CATALOG_TABLES + SET_TABLES))
        write_manifest(manifest_path, manifest)
    except (OSError, HTTPException, BadZipFile, ValueError, psycopg.Error) as error:
        parser.exit(1, f"Catalog load failed: {error}\n")
    print(json.dumps(manifest, indent=2, ensure_ascii=False))
    print(f"Manifest written to {manifest_path}")


if __name__ == "__main__":
    main()
