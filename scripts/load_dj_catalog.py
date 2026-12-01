"""Install the curated DJ catalog in a fresh SetFlow database."""

from __future__ import annotations

import argparse
from collections import Counter
import csv
from dataclasses import dataclass
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
from psycopg import Connection

from .common import CATALOG_TABLES, SET_TABLES, count_rows, insert_set, owner_dsn, write_manifest
from .load_data import Catalog, Track, load_track_rows, write_rows


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CATALOG = ROOT / "catalog" / "dj_tracks.csv"
VECTOR_GENRES = ("Pop", "Hyperpop", "Rap", "House", "Techno", "Drum & Bass")
GENRES = (*VECTOR_GENRES, "EDM", "Trance", "Melodic House & Techno", "Dubstep")
GENRE_IDS = {name: number for number, name in enumerate(GENRES, 1)}
SOURCE_HOSTS = {
    "www.beatport.com", "soundcloud.com", "m.soundcloud.com", "music.apple.com",
    "www.billboard.com", "ca.billboard.com", "songbpm.com", "tunebat.com",
}
CSV_FIELDS = (
    "catalog_id", "title", "artist", "genres", "duration_seconds", "listed_bpm", "musical_key",
    "source_url", "selection_url", "tempo_url",
)


@dataclass(frozen=True)
class Recording:
    catalog_id: int
    title: str
    artist: str
    genres: tuple[str, ...]
    duration_seconds: int
    listed_bpm: float | None
    musical_key: str | None
    source_url: str
    selection_url: str | None
    tempo_url: str | None

    @property
    def mix_bpm(self) -> float | None:
        if self.listed_bpm is not None and self.genres[0] == "Drum & Bass" and 80 <= self.listed_bpm < 96:
            return 2 * self.listed_bpm
        return self.listed_bpm


def source_url(value: str) -> str | None:
    if not value:
        return None
    url = urlsplit(value)
    if (url.scheme != "https" or url.hostname not in SOURCE_HOSTS or url.username is not None
            or url.port is not None or not url.path or any(character.isspace() for character in value)):
        raise ValueError(f"Invalid source URL: {value}")
    return value


def read_recording(row: dict[str, str]) -> Recording:
    catalog_id = int(row["catalog_id"])
    duration = int(row["duration_seconds"])
    genres = tuple(row["genres"].split("|"))
    if not genres or len(set(genres)) != len(genres) or any(genre not in GENRE_IDS for genre in genres):
        raise ValueError("Provide distinct catalog genres. List the primary genre first.")
    if catalog_id < 1 or duration < 1 or not row["title"] or not row["artist"]:
        raise ValueError("ID, duration, title, and artist are required.")
    primary_source = source_url(row["source_url"])
    if primary_source is None:
        raise ValueError("A source link is required.")
    bpm = float(row["listed_bpm"]) if row["listed_bpm"] else None
    tempo_url = source_url(row["tempo_url"])
    if bpm is not None and not 40 <= bpm <= 250:
        raise ValueError("Listed BPM must be between 40 and 250.")
    if bpm is None and tempo_url:
        raise ValueError("A tempo source is only used with a listed BPM.")
    if bpm is not None and not tempo_url:
        if urlsplit(primary_source).hostname != "www.beatport.com":
            raise ValueError("Supply a tempo source for BPM from a different listing.")
        tempo_url = primary_source
    return Recording(catalog_id, row["title"], row["artist"], genres, duration, bpm, row["musical_key"] or None,
                     primary_source, source_url(row["selection_url"]), tempo_url)


def read_recordings(source: str) -> list[Recording]:
    reader = csv.DictReader(StringIO(source, newline=""))
    if tuple(reader.fieldnames or ()) != CSV_FIELDS:
        raise ValueError(f"Expected columns: {', '.join(CSV_FIELDS)}")
    recordings = []
    for row in reader:
        try:
            if None in row or any(value is None for value in row.values()):
                raise ValueError("Expected one value per CSV column.")
            recordings.append(read_recording({key: value.strip() for key, value in row.items()}))
        except ValueError as error:
            raise ValueError(f"CSV line {reader.line_num}: {error}") from error
    if not recordings or len({track.catalog_id for track in recordings}) != len(recordings):
        raise ValueError("Provide a nonempty catalog with unique IDs.")
    identities = {(track.title.casefold(), track.artist.casefold()) for track in recordings}
    if len(identities) != len(recordings):
        raise ValueError("Each artist and recording title pair must be unique.")
    return sorted(recordings, key=lambda track: track.catalog_id)


def mix_vector(track: Recording) -> str:
    primary, *secondary = track.genres
    features = [1.0 if genre == primary else 0.65 if genre in secondary else 0.0 for genre in VECTOR_GENRES]
    tempo = 0.65 * min((track.mix_bpm or 0) / 200, 1)
    length = 0.30 * min(track.duration_seconds / 600, 1)
    return json.dumps([*features, tempo, length])


def load_dj_catalog(connection: Connection, recordings: list[Recording]) -> dict:
    artist_ids = {name: number for number, name in enumerate(sorted({track.artist for track in recordings}), 1)}
    tracks = [
        Track(track.catalog_id, artist_ids[track.artist], track.artist, track.title, track.duration_seconds,
              frozenset({GENRE_IDS[track.genres[0]]}), frozenset(GENRE_IDS[name] for name in track.genres))
        for track in recordings
    ]
    genres = [(genre_id, name, None) for name, genre_id in GENRE_IDS.items()]
    ids = load_track_rows(connection, Catalog(genres, tracks, {}, Counter()))
    connection.execute((ROOT / "database" / "dj_catalog.sql").read_text(encoding="utf-8"))
    write_rows(
        connection, "COPY audio_feature (track_id, tempo_bpm, feature_vector) FROM STDIN",
        ((ids[track.catalog_id], track.mix_bpm, mix_vector(track)) for track in recordings),
    )
    write_rows(
        connection,
        """COPY dj_track_source (track_id, source_url, selection_url, tempo_url, listed_bpm, musical_key) FROM STDIN""",
        ((ids[track.catalog_id], track.source_url, track.selection_url, track.tempo_url, track.listed_bpm, track.musical_key)
         for track in recordings),
    )
    house = [track for track in recordings if track.genres[0] == "House" and track.mix_bpm is not None]
    starter = None
    if len(house) >= 2:
        starter = insert_set(connection, "Club Warmup", [ids[track.catalog_id] for track in house[:2]])
    return {
        "profile": "dj",
        "counts": count_rows(connection, CATALOG_TABLES + SET_TABLES + ("dj_track_source",)),
        "tracks_by_primary_genre": dict(Counter(track.genres[0] for track in recordings)),
        "tracks_with_bpm": sum(track.listed_bpm is not None for track in recordings),
        "starter_draft_id": starter,
        "vector_fields": [*VECTOR_GENRES, "scaled_mix_bpm", "scaled_duration"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--dsn", help="Owner connection string. Defaults to SETFLOW_OWNER_DSN.")
    parser.add_argument("--manifest", type=Path, default=Path(".local/dj-catalog.json"))
    args = parser.parse_args()
    dsn = owner_dsn(parser, args.dsn)
    try:
        raw = args.csv.read_bytes()
        recordings = read_recordings(raw.decode("utf-8-sig"))
        with psycopg.connect(dsn) as connection:
            summary = load_dj_catalog(connection, recordings)
            connection.execute("ANALYZE")
        summary["catalog_sha256"] = sha256(raw).hexdigest()
        write_manifest(args.manifest, summary)
    except (OSError, ValueError, psycopg.Error) as error:
        parser.exit(1, f"DJ catalog load failed: {error}\n")
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
