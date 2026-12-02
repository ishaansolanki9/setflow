"""Resolve selected recordings to transient Sonovault mix metadata."""

from collections import OrderedDict
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from math import isfinite
import re
from threading import Lock
from time import monotonic
from unicodedata import combining, normalize
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app.mixing import MixTrack, camelot, estimate_intensity, genre_profile


RESOLVE_URL = "https://api.sonovault.now/v1/tracks/resolve"
CACHE_TTL = 3600


@dataclass(frozen=True, slots=True)
class Recording:
    title: str
    artist: str
    duration: int | None
    musicbrainz_id: str | None

    @classmethod
    def from_row(cls, row):
        mbid = row.get("external_id") if row.get("catalog_kind") == "musicbrainz" else None
        return cls(row["title"], row["artist_name"], row.get("duration_seconds"), mbid)

    @classmethod
    def from_musicbrainz(cls, recording):
        return cls(recording["title"].strip(), recording["artist"].strip(), recording.get("duration"), recording["id"])


@dataclass(frozen=True, slots=True)
class Measurements:
    bpm: float | None = None
    key: str | None = None
    genres: tuple[str, ...] = ()
    catalog_id: int | None = None


@dataclass(frozen=True, slots=True)
class Verification:
    values: dict[Recording, Measurements]
    checked: frozenset[Recording]
    issue: str | None


class SonovaultError(RuntimeError):
    pass


def _words(text, *, credits=False):
    if not isinstance(text, str):
        return ()
    text = normalize("NFKD", text.casefold().replace("'", "").replace("’", ""))
    tokens = re.findall(r"[^\W_]+", "".join(char for char in text if not combining(char)))
    if credits:
        tokens = [word for word in tokens if word not in {"and", "feat", "featuring", "ft", "with"}]
    return tuple(tokens)


def _title_words(title):
    if not isinstance(title, str):
        return ()
    title = re.sub(r"\s*[\[(](?:feat\.?|featuring|ft\.?)\s+[^\])]+[\])]\s*$", "", title, flags=re.IGNORECASE)
    return _words(title)


def _same_recording(query, result, *, by_id):
    duration = result.get("duration")
    if query.duration and isinstance(duration, (int, float)) and duration > 0:
        tolerance = max(5, min(12, query.duration * 0.04))
        if abs(query.duration - duration) > tolerance:
            return False
    if _title_words(query.title) != _title_words(result.get("title") or ""):
        return False
    if by_id:
        return True
    credits = result.get("artists")
    if not isinstance(credits, list):
        return False
    artists = [_words(credit.get("name"), credits=True) for credit in credits if isinstance(credit, dict)]
    actual = tuple(word for artist in artists for word in artist)
    expected = _words(query.artist, credits=True)
    return bool(artists and expected and (expected == artists[0] or sorted(expected) == sorted(actual)))


def _measurements(track):
    tempo = track.get("bpm")
    bpm = float(tempo) if type(tempo) in (int, float) and isfinite(tempo) and 40 <= tempo <= 250 else None
    identifier = track.get("id")
    catalog_id = identifier if type(identifier) is int and identifier > 0 else None
    tags = []
    for field in ("subgenre", "genre"):
        values = track.get(field)
        if isinstance(values, list):
            tags.extend(value.strip() for value in values if isinstance(value, str) and value.strip())
    genres = tuple(dict.fromkeys(tags))
    for key in (track.get("key_alphanumeric"), track.get("key_musical")):
        if not isinstance(key, str):
            continue
        if re.fullmatch(r"[A-G][#♯b♭]?", key.strip()):
            key = f"{key.strip()} major"
        parsed = camelot(key)
        if parsed:
            return Measurements(bpm, f"{parsed[0]}{parsed[1]}", genres, catalog_id)
    return Measurements(bpm, genres=genres, catalog_id=catalog_id)


class Sonovault:
    def __init__(self, api_key):
        self._api_key = api_key
        self.scope = sha256(api_key.encode()).hexdigest()
        self._lock = Lock()
        self._exact = OrderedDict()
        self._names = OrderedDict()
        self._retry_at = 0.0
        self._issue = ""

    def _pause(self, message, seconds):
        self._retry_at = monotonic() + seconds
        self._issue = message
        return SonovaultError(message)

    def _resolve(self, batch, by_id):
        payload = {
            "input_type": "musicbrainz_id" if by_id else "track_name",
            "items": [recording.musicbrainz_id if by_id else {"artist": recording.artist, "title": recording.title}
                      for recording in batch],
        }
        request = Request(RESOLVE_URL, json.dumps(payload).encode(),
                          {"Accept": "application/json", "Content-Type": "application/json"}, method="POST")
        request.add_unredirected_header("X-api-key", self._api_key)
        try:
            with urlopen(request, timeout=8) as response:
                rows = json.load(response)["results"]
            if not isinstance(rows, list) or len(rows) != len(batch):
                raise ValueError("Resolve response did not match the batch size.")
            if any(not isinstance(row, dict) or row.get("status") not in {"matched", "not_found", "skipped_no_credits"}
                   for row in rows):
                raise ValueError("Resolve response contained an unknown result.")
            return rows
        except HTTPError as error:
            if error.code in (401, 403):
                raise self._pause("Sonovault rejected the API key. Check the key and email verification.", 60) from error
            if error.code == 429:
                retry = error.headers.get("Retry-After") or error.headers.get("RateLimit-Reset", "")
                delay = max(1, int(retry)) if retry.isdecimal() else 60
                raise self._pause("Sonovault reached a lookup limit. Try again later.", delay) from error
            raise SonovaultError("Sonovault lookup is temporarily unavailable.") from error
        except (OSError, ValueError, TypeError, KeyError) as error:
            raise SonovaultError("Sonovault lookup is temporarily unavailable.") from error

    def _fill(self, recordings, *, by_id):
        cache = self._exact if by_id else self._names
        for offset in range(0, len(recordings), 100):
            batch = recordings[offset:offset + 100]
            skipped = False
            for query, row in zip(batch, self._resolve(batch, by_id), strict=True):
                status, track = row.get("status"), row.get("track")
                if status == "skipped_no_credits":
                    skipped = True
                    continue
                matched = status == "matched" and isinstance(track, dict) and _same_recording(query, track, by_id=by_id)
                cache[query] = (monotonic() + CACHE_TTL, _measurements(track) if matched else None)
                cache.move_to_end(query)
            if skipped:
                raise self._pause("Sonovault has used up its monthly lookup credits.", 60)

    def _needs_name(self, recording):
        return recording not in self._names and self._exact.get(recording, (0, None))[1] is None

    def measurements(self, recordings, *, fetch, exact_only=False):
        result = self._lookup(recordings, fetch=fetch, exact_only=exact_only)
        return result.values, result.issue

    def verify(self, recordings, *, fetch):
        return self._lookup(recordings, fetch=fetch, exact_only=True)

    def _lookup(self, recordings, *, fetch, exact_only):
        requested = dict.fromkeys(recordings)
        with self._lock:
            now = monotonic()
            for cache in (self._exact, self._names):
                while cache and next(iter(cache.values()))[0] <= now:
                    cache.popitem(last=False)
            exact = [recording for recording in requested if recording.musicbrainz_id and recording not in self._exact]
            issue = None
            if fetch and (exact or (not exact_only and any(map(self._needs_name, requested)))):
                if now < self._retry_at:
                    issue = self._issue
                else:
                    try:
                        self._fill(exact, by_id=True)
                        if not exact_only:
                            self._fill([recording for recording in requested if self._needs_name(recording)], by_id=False)
                    except SonovaultError as error:
                        issue = str(error)
            results = {}
            for recording in requested:
                value = self._exact.get(recording, (0, None))[1]
                if value is None and not exact_only:
                    value = self._names.get(recording, (0, None))[1]
                if value is not None:
                    results[recording] = value
            checked = frozenset(recording for recording in requested if recording in self._exact)
            return Verification(results, checked, issue)


def mix_ready_level(value, rating=None):
    if value is None or value.bpm is None or not genre_profile(value.genres)[0]:
        return None
    return rating if rating is not None else estimate_intensity(value.genres)


def _with_measurements(track, value):
    bpm = value.bpm if not track.bpm else None
    key = value.key if camelot(track.key) is None else None
    genres = value.genres if not track.genres else ()
    fields = tuple(name for name, field in (("BPM", bpm), ("key", key), ("genre", genres)) if field)
    return replace(track, bpm=bpm or track.bpm, key=key or track.key,
                   genres=genres or track.genres, sonovault_fields=fields)


def online_mix_track(recording, value, saved=None):
    if saved is None:
        track = MixTrack(recording["id"], recording["title"], recording["artist"], kind="musicbrainz")
    else:
        track = replace(MixTrack.from_row(saved), id=recording["id"])
    track = replace(track, version=recording.get("version"), artist_ids=tuple(recording.get("artist_ids", ())))
    return _with_measurements(track, value)


def mixing_tracks(rows, client, *, fetch=False):
    tracks = {row["track_id"]: MixTrack.from_row(row) for row in rows}
    if client is None:
        return tracks, None
    queries = {row["track_id"]: Recording.from_row(row) for row in rows
               if not row.get("tempo_bpm") or camelot(row.get("musical_key")) is None or not row.get("genres")}
    measurements, issue = client.measurements(queries.values(), fetch=fetch)
    for track_id, recording in queries.items():
        value = measurements.get(recording)
        if value is not None:
            tracks[track_id] = _with_measurements(tracks[track_id], value)
    return tracks, issue


def mix_ready_tracks(rows, client, *, fetch=False):
    if client is None:
        return {}, None
    recordings = {Recording.from_row(row): row for row in rows if row.get("catalog_kind") == "musicbrainz"}
    measurements, issue = client.measurements(recordings, fetch=fetch, exact_only=True)
    tracks = {}
    for recording, value in measurements.items():
        row = recordings[recording]
        if mix_ready_level(value, row.get("intensity_rating")) is not None:
            tracks[row["track_id"]] = _with_measurements(MixTrack.from_row(row), value)
    return tracks, issue
