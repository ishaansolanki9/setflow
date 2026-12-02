"""Search MusicBrainz recordings, artists, and albums through its public API."""

import json
import re
from threading import Lock
from time import monotonic, sleep
from unicodedata import combining, normalize
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import UUID


_lock = Lock()
_next_request = 0.0
IGNORED_WORDS = {"a", "an", "and", "by", "feat", "featuring", "ft", "in", "of", "on", "the", "with"}
RECORDING_PAGE_SIZE = 100


def _fetch(request):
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
                    return json.load(response)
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


def _get(resource, **params):
    url = f"https://musicbrainz.org/ws/2/{resource}?" + urlencode({"fmt": "json", **params})
    request = Request(url, headers={"User-Agent": "SetFlow/2.0 (https://github.com/ishaansolanki9/setflow)",
                                    "Accept": "application/json"})
    return _fetch(request)


def _escaped(text):
    return re.sub(r'([+\-&|!(){}\[\]^"~*?:\\/])', r"\\\1", text)


def _title_artist_pairs(text, title_field):
    parts = re.split(r"\s+(?:[-–—]|by)\s+", text, maxsplit=1, flags=re.IGNORECASE)
    words = text.split()
    partitions = [(" ".join(words[:i]), " ".join(words[i:])) for i in range(1, len(words))] if len(words) <= 9 else []
    if len(parts) == 2:
        partitions.insert(0, tuple(parts))
    for left, right in dict.fromkeys(partitions):
        left, right = _escaped(left), _escaped(right)
        yield f'({title_field}:"{left}" AND artistname:"{right}")^20'
        yield f'({title_field}:"{right}" AND artistname:"{left}")^20'


def _recording_query(text):
    phrase = _escaped(text)
    matches = [f'recording:"{phrase}"^4', f'artistname:"{phrase}"^2', f'(recording:"{phrase}" AND status:official)^5']
    # Credit and recording words may appear in either order in the search box.
    words = list(dict.fromkeys(re.findall(r"[^\W_]+(?:['’][^\W_]+)*", text)))
    keywords = [word for word in words if word.casefold() not in IGNORED_WORDS] or words
    if len(keywords) > 1:
        matches.append("(" + " AND ".join(
            f'(recording:"{_escaped(word)}" OR artistname:"{_escaped(word)}" OR creditname:"{_escaped(word)}")'
            for word in keywords[:12]
        ) + ")")
    matches.extend(_title_artist_pairs(text, "recording"))
    return " OR ".join(matches)


def _terms(text):
    folded = "".join(character for character in normalize("NFKD", text.casefold()) if not combining(character))
    return tuple(word for word in re.findall(r"[^\W_]+", folded) if word != "by")


def _credits(entity):
    return "".join(f"{credit.get('name') or credit.get('artist', {}).get('name', '')}{credit.get('joinphrase', '')}"
                   for credit in entity.get("artist-credit", ())).strip()


def _recording(record, *, track=None, release=None, default_artist=None):
    item = track or record
    title = item.get("title") or record.get("title")
    artist = _credits(item) or _credits(record) or _credits(release or {}) or default_artist
    if not (title and artist and record.get("id")):
        return None
    recording_id = str(UUID(record["id"]))
    length = item.get("length") or record.get("length")
    releases = record.get("releases") or []
    source = release or (releases[0] if releases else {})
    date = (release or {}).get("date") or record.get("first-release-date") or ""
    credits = record.get("artist-credit") or item.get("artist-credit") or ()
    return {"id": recording_id, "title": title, "artist": artist,
            "duration": round(length / 1000) if length and length >= 1000 else None,
            "artist_ids": tuple(credit["artist"]["id"] for credit in credits if credit.get("artist", {}).get("id")),
            "version": record.get("disambiguation"), "release": source.get("title"),
            "year": date[:4], "url": f"https://musicbrainz.org/recording/{recording_id}"}


def recordings_page(query, offset=0, *, limit=RECORDING_PAGE_SIZE, default_artist=None):
    payload = _get("recording", query=query, limit=limit, offset=offset)
    records = payload.get("recordings", ())
    rows = [row for record in records if (row := _recording(record, default_artist=default_artist))]
    return rows, len(records), payload.get("count", offset + len(records))


def search_recordings(query, artist="", *, album="", offset=0, limit=RECORDING_PAGE_SIZE):
    title = query.strip()[:150]
    performer = artist.strip()[:150]
    release = album.strip()[:150]
    if not (title or performer or release):
        return [], 0, 0
    filtered = bool(performer or release)
    if filtered:
        fields = (("recording", title), ("artistname", performer), ("release", release))
        lookup = " AND ".join(f'{field}:"{_escaped(text)}"' for field, text in fields if text)
    else:
        lookup = _recording_query(title)
    results, returned, total = recordings_page(lookup, offset, limit=limit)
    if not filtered:
        query_terms = _terms(title)

        def rank(result):
            name, credit = _terms(result["title"]), _terms(result["artist"])
            year = result["year"]
            if query_terms in (name + credit, credit + name):
                return 0, not bool(year), year
            if query_terms == name:
                return 1, not bool(year), year
            return (1, False, "") if query_terms == credit else (2, False, "")

        results.sort(key=rank)
    return results, returned, total


def search_artists(query):
    term = query.strip()[:150]
    if not term:
        return []
    phrase = _escaped(term)
    payload = _get("artist", query=f'artist:"{phrase}"^5 OR alias:"{phrase}"', limit=15)
    artists = payload.get("artists", [])
    terms = _terms(term)
    artists.sort(key=lambda artist: _terms(artist["name"]) != terms)
    return artists


def search_albums(query, artist=""):
    term = query.strip()[:150]
    performer = artist.strip()[:150]
    if not term:
        return []
    phrase = _escaped(term)
    matches = [f'releasegroup:"{phrase}"^5', f'release:"{phrase}"', f'alias:"{phrase}"',
               f'(releasegroup:"{phrase}" AND primarytype:album)^4']
    if performer:
        lookup = f'({" OR ".join(matches)}) AND artistname:"{_escaped(performer)}"'
    else:
        matches.extend(_title_artist_pairs(term, "releasegroup"))
        lookup = " OR ".join(matches)
    groups = _get("release-group", query=lookup, limit=25).get("release-groups", [])
    return [_album(group) for group in groups]


def _album(group):
    types = [group.get("primary-type"), *(group.get("secondary-types") or [])]
    return {"id": group["id"], "title": group["title"], "artist": _credits(group),
            "date": group.get("first-release-date") or "", "type": " · ".join(filter(None, types))}


def artist_recordings_page(artist_id, artist_name, offset, *, title="", limit=RECORDING_PAGE_SIZE):
    artist = f"arid:{UUID(artist_id)}"
    if title:
        query = f'{artist} AND recording:"{_escaped(title)}"'
    else:
        released = f'{artist} AND status:official AND isrc:* AND video:false AND NOT comment:"dj mix"'
        query = f'{artist} OR ({released})^3 OR ({released} AND primarytype:single AND tnum:1)^5'
    return recordings_page(query, offset, limit=limit, default_artist=artist_name)


def discovery_queries(genre_groups):
    queries = []
    for genres in genre_groups:
        tags = [f'tag:"{_escaped(genre)}"' for genre in genres]
        queries.append(f"({' OR '.join(tags)}) AND isrc:* AND status:official AND video:false")
    return tuple(dict.fromkeys(queries))


def album_editions(album_id):
    payload = _get("release", inc="media", limit=100, **{"release-group": str(UUID(album_id))})
    editions = []
    for release in payload.get("releases", ()):
        media = release.get("media") or []
        formats = list(dict.fromkeys(disc["format"] for disc in media if disc.get("format")))
        editions.append({"id": release["id"], "title": release["title"], "date": release.get("date") or "",
                         "country": release.get("country"), "format": ", ".join(formats), "status": release.get("status"),
                         "count": sum(disc.get("track-count") or 0 for disc in media)})
    editions.sort(key=lambda edition: (edition["status"] != "Official", not edition["count"],
                                       not edition["date"], edition["date"], edition["id"]))
    return editions


def edition_tracks(release_id):
    release = _get(f"release/{UUID(release_id)}", inc="recordings+artist-credits")
    media = release.get("media") or []
    rows = []
    for disc in media:
        for track in disc.get("tracks") or []:
            row = _recording(track.get("recording") or {}, track=track, release=release)
            if row:
                number = track.get("number") or track.get("position") or ""
                row["position"] = f"{disc.get('position') or 1}.{number}" if len(media) > 1 else str(number)
                rows.append(row)
    return rows
