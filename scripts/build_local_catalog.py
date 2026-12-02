"""Build a BPM and genre CSV from published track datasets."""

from __future__ import annotations

import argparse
import ast
from collections import Counter
import csv
from dataclasses import dataclass, replace
from functools import lru_cache
from hashlib import file_digest
from io import TextIOWrapper
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from unicodedata import normalize
from urllib.request import urlopen
from zipfile import BadZipFile, ZipFile

from .load_dj_catalog import DEFAULT_CATALOG, read_recordings


DEFAULT_CSV = Path(".local/tracks.csv")
DOWNLOADS = {
    "zenodo_tracks.csv": (
        "https://zenodo.org/records/11453410/files/tracks.csv?download=1",
        "md5", "c32dffb8f9a62fec8c5892b464d7ea42",
    ),
    "spotify_tracks.csv": (
        "https://huggingface.co/datasets/maharshipandya/spotify-tracks-dataset/resolve/"
        "635b034f69257814eff850a5c2b3346fe458134f/dataset.csv",
        "sha256", "b202fa49909b2d5cef71a04b1d21243cfeb36414535f2ca9272aa646721177bd",
    ),
    "musicoset_metadata.zip": (
        "https://zenodo.org/records/4904639/files/musicoset_metadata.zip?download=1",
        "sha256", "ce9983432f67fdd8689a0b2cc8d998ac7e1efb55c70e8210e3e17c6b16818ec4",
    ),
    "musicoset_songfeatures.zip": (
        "https://zenodo.org/records/4904639/files/musicoset_songfeatures.zip?download=1",
        "sha256", "b14d75255f82541bd2cfab56d34b937e616770269fff1455abc0afe1ccc146dd",
    ),
}
SOURCES = {
    "Chart and playlist tracks": "https://zenodo.org/records/11453410",
    "Spotify Tracks Dataset": "https://huggingface.co/datasets/maharshipandya/spotify-tracks-dataset",
    "MusicOSet": "https://zenodo.org/records/4904639",
}
FIELDS = (
    "recording_id", "title", "artist", "album", "genre", "bpm", "duration_seconds", "energy",
    "popularity", "source", "source_url",
)
ARTIST_SEPARATOR = re.compile(r"\s*(?:;|\s+(?:&|feat\.?|ft\.?)\s+)\s*", re.IGNORECASE)
GENRE_NAMES = {
    "hip hop": "Hip-Hop", "r n b": "R&B", "r&b": "R&B", "rap": "Hip-Hop",
    "r and b": "R&B", "drum and bass": "Drum & Bass", "drum & bass": "Drum & Bass",
    "edm": "EDM", "idm": "IDM", "uk garage": "UK Garage", "uk hip hop": "UK Hip-Hop",
    "trip hop": "Trip-Hop", "lo fi": "Lo-Fi",
}


@dataclass(frozen=True, slots=True)
class Track:
    recording_id: str
    title: str
    artist: str
    album: str
    genres: tuple[str, ...]
    bpm: float
    duration: int | None
    energy: float | None
    popularity: int | None
    source: str
    url: str


def download(directory, name):
    url, algorithm, checksum = DOWNLOADS[name]
    destination = directory / name
    if destination.is_file():
        with destination.open("rb") as handle:
            if file_digest(handle, algorithm).hexdigest() == checksum:
                return destination
    print(f"Downloading {name}…", flush=True)
    with NamedTemporaryFile(dir=directory, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            with urlopen(url, timeout=45) as response:
                while chunk := response.read(1_048_576):
                    handle.write(chunk)
            handle.close()
            with temporary.open("rb") as source:
                if file_digest(source, algorithm).hexdigest() != checksum:
                    raise ValueError(f"Unexpected checksum for {name}.")
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
    return destination


def clean(value):
    return " ".join(str(value or "").replace("\x00", "").split())


@lru_cache(maxsize=24_000)
def comparison_text(value):
    folded = normalize("NFKD", value.casefold().replace("’", "'").replace("'", ""))
    return " ".join("".join(c if c.isalnum() else " " for c in folded if not 0x300 <= ord(c) <= 0x36F).split())


@lru_cache(maxsize=6_000)
def genre_name(value):
    words = clean(value.replace("-", " ").replace("|", " ")).casefold()
    if words in {"", "other", "unknown", "unclassified", "uncategorized", "nan"}:
        return ""
    return GENRE_NAMES.get(words, words.title())


@lru_cache(maxsize=32_000)
def parse_genres(value):
    try:
        tags = ast.literal_eval(value or "[]")
    except (SyntaxError, ValueError):
        return ()
    if not isinstance(tags, list):
        return ()
    names = (genre_name(tag) for tag in tags if isinstance(tag, str))
    return tuple(dict.fromkeys(filter(None, names)))


def number(value, low, high):
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if low <= parsed <= high else None


def make_track(identifier, title, artist, album, genres, data, source):
    bpm = number(data.get("tempo"), 40, 250)
    duration = number(data.get("duration_ms"), 1000, 86_400_000)
    popularity = number(data.get("popularity"), 0, 100)
    title, artist = clean(title), clean(artist).replace(";", " & ")
    if not (identifier and title and artist and genres and bpm):
        return None
    return Track(f"spotify:{identifier}", title, artist, clean(album), genres, bpm,
                 round(duration / 1000) if duration else None, number(data.get("energy"), 0, 1),
                 int(popularity) if popularity is not None else None, source, SOURCES[source])


def snapshot_tracks(path, *, large):
    source = "Chart and playlist tracks" if large else "Spotify Tracks Dataset"
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if large:
                genres = parse_genres(row["genres"])
                title, artist = row["name"], row["track_artists"]
            else:
                genres = tuple(filter(None, (genre_name(row["track_genre"]),)))
                title, artist = row["track_name"], row["artists"]
            track = make_track(row["track_id"], title, artist, row["album_name"], genres, row, source)
            if track is not None:
                yield track


def zip_rows(archive, table):
    with TextIOWrapper(archive.open(table), encoding="utf-8-sig", newline="") as handle:
        yield from csv.DictReader(handle, delimiter="\t")


def chart_tracks(metadata, features):
    with ZipFile(metadata) as archive:
        artists = {row["artist_id"]: genre_name(row["main_genre"])
                   for row in zip_rows(archive, "musicoset_metadata/artists.csv")}
        albums = {row["album_id"]: row["name"] for row in zip_rows(archive, "musicoset_metadata/albums.csv")}
        album_for_song = {}
        for row in zip_rows(archive, "musicoset_metadata/tracks.csv"):
            album_for_song.setdefault(row["song_id"], albums.get(row["album_id"], ""))
        songs = {row["song_id"]: row for row in zip_rows(archive, "musicoset_metadata/songs.csv")}
    with ZipFile(features) as archive:
        for row in zip_rows(archive, "musicoset_songfeatures/acoustic_features.csv"):
            identifier = row["song_id"]
            if identifier not in songs:
                continue
            song = songs[identifier]
            credit = ast.literal_eval(song["artists"])
            genres = tuple(dict.fromkeys(artists[artist_id] for artist_id in credit if artists.get(artist_id)))
            track = make_track(identifier, song["song_name"], " & ".join(credit.values()),
                               album_for_song.get(identifier, ""), genres, {**row, "popularity": song["popularity"]},
                               "MusicOSet")
            if track is not None:
                yield track


def dj_editions():
    for row in read_recordings(DEFAULT_CATALOG.read_text(encoding="utf-8")):
        bpm = row.mix_bpm
        if bpm is not None:
            yield Track(f"setflow:{row.catalog_id}", row.title, row.artist, "", row.genres, bpm,
                        row.duration_seconds, None, None, "DJ chart picks", row.tempo_url or row.source_url)


def merge_editions(tracks):
    by_id = {}
    for track in tracks:
        old = by_id.get(track.recording_id)
        if old:
            track = replace(old, genres=tuple(dict.fromkeys((*old.genres, *track.genres))),
                            album=old.album or track.album, duration=old.duration or track.duration,
                            popularity=max((v for v in (old.popularity, track.popularity) if v is not None), default=None))
        by_id[track.recording_id] = track
    by_edition = {}
    for track in by_id.values():
        credit = " & ".join(sorted(comparison_text(part) for part in ARTIST_SEPARATOR.split(track.artist)))
        signature = comparison_text(track.title), credit, comparison_text(track.album)
        old = by_edition.get(signature)
        if old is None or (track.popularity or 0) > (old.popularity or 0):
            by_edition[signature] = track
    return by_edition.values()


def build(directory, output, *, small=False):
    directory.mkdir(parents=True, exist_ok=True)
    inputs = {name: download(directory, name) for name in DOWNLOADS if not (small and name == "zenodo_tracks.csv")}

    def tracks():
        if not small:
            yield from snapshot_tracks(inputs["zenodo_tracks.csv"], large=True)
        yield from snapshot_tracks(inputs["spotify_tracks.csv"], large=False)
        yield from chart_tracks(inputs["musicoset_metadata.zip"], inputs["musicoset_songfeatures.zip"])
        yield from dj_editions()

    output.parent.mkdir(parents=True, exist_ok=True)
    counts = Counter()
    with NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=output.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            writer = csv.writer(handle)
            writer.writerow(FIELDS)
            for row in merge_editions(tracks()):
                writer.writerow((row.recording_id, row.title, row.artist, row.album, "|".join(row.genres), row.bpm,
                                 row.duration, row.energy, row.popularity, row.source, row.url))
                counts[row.source] += 1
            handle.close()
            if not counts:
                raise ValueError("No tracks with title, artist, BPM, and genre were found.")
            temporary.replace(output)
        finally:
            temporary.unlink(missing_ok=True)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=Path, default=Path(".local/offline-sources"))
    parser.add_argument("--output", type=Path, default=DEFAULT_CSV)
    parser.add_argument("--small", action="store_true", help="Skip the 931 MB chart and playlist snapshot.")
    args = parser.parse_args()
    try:
        counts = build(args.sources, args.output, small=args.small)
    except (OSError, BadZipFile, ValueError) as error:
        parser.exit(1, f"Could not build the catalog: {error}\n")
    for source, count in sorted(counts.items()):
        print(f"{source}: {count:,}")
    print(f"Wrote {counts.total():,} tracks to {args.output.resolve()}")


if __name__ == "__main__":
    main()
