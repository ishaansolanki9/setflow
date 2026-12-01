"""Opt-in recording lookup through the public MusicBrainz API."""

import json
import re
from threading import Lock
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import UUID


_lock = Lock()
_next_request = 0.0


def _fetch_recordings(request):
    global _next_request
    message = "MusicBrainz lookup is unavailable. Try again in a moment."
    for attempt in range(3):
        with _lock:
            delay = _next_request - monotonic()
            if delay > 5:
                raise RuntimeError(message)
            sleep(max(0, delay))
            _next_request = monotonic() + 1.1
            try:
                with urlopen(request, timeout=7) as response:
                    return json.load(response)["recordings"]
            except HTTPError as error:
                if error.code not in (429, 502, 503, 504):
                    raise RuntimeError(message) from error
                retry_after = error.headers.get("Retry-After", "")
                backoff = max(1.2 * 2 ** attempt, int(retry_after) if retry_after.isdecimal() else 0)
                _next_request = monotonic() + backoff
                if attempt == 2 or backoff > 5:
                    raise RuntimeError(message) from error
            except (OSError, ValueError, KeyError) as error:
                if attempt == 2:
                    raise RuntimeError(message) from error


def search_recordings(query, artist=""):
    title = query.strip()[:150]
    performer = artist.strip()[:150]
    if max(len(title), len(performer)) < 2:
        return []

    def escape(text):
        return re.sub(r'([+\-&|!(){}\[\]^"~*?:\\/])', r"\\\1", text)

    terms = []
    if title:
        terms.append(f'recording:"{escape(title)}"' if performer else escape(title))
    if performer:
        terms.append(f'artist:"{escape(performer)}"')
    url = "https://musicbrainz.org/ws/2/recording/?" + urlencode({"query": " AND ".join(terms), "fmt": "json", "limit": 20})
    request = Request(url, headers={"User-Agent": "SetFlow/2.0 (https://github.com/ishaansolanki9/setflow)",
                                    "Accept": "application/json"})

    results = []
    for record in _fetch_recordings(request):
        parts = record.get("artist-credit") or []
        artist = "".join(f"{credit.get('name', '')}{credit.get('joinphrase', '')}" for credit in parts).strip()
        if not artist or not record.get("title"):
            continue
        recording_id = str(UUID(record["id"]))
        length = record.get("length")
        releases = record.get("releases") or []
        results.append({"id": recording_id, "title": record["title"], "artist": artist,
                        "duration": round(length / 1000) if length and length >= 1000 else None,
                        "release": releases[0].get("title") if releases else None,
                        "year": (record.get("first-release-date") or "")[:4],
                        "url": f"https://musicbrainz.org/recording/{recording_id}"})
    return results
