"""Search MusicBrainz and show recordings with usable Sonovault measurements."""

from dataclasses import dataclass, field
from functools import partial
from html import escape
import re

import streamlit as st

import app.musicbrainz as mb
import app.studio_store as store
from app.mixing import INTENSITY_LEVELS, MixTrack
from app.sonovault import Recording, mix_ready_level, online_mix_track


_cached = st.cache_data(ttl=1200, show_spinner=False, max_entries=128)
_recordings = _cached(mb.search_recordings)
_artists = _cached(mb.search_artists)
_albums = _cached(mb.search_albums)
_artist_page = _cached(mb.artist_recordings_page)
_editions = _cached(mb.album_editions)
_edition_tracks = _cached(mb.edition_tracks)
_candidate_page = _cached(mb.recordings_page)
_DJ_MIX = re.compile(r"\bpart of\b.*\bdj[\s‐‑–—-]+mix\b", re.IGNORECASE)
DISCOVERY_PAGE_SIZE = 24


@dataclass(frozen=True, slots=True)
class MixReadyRecording:
    recording: dict
    track: MixTrack
    catalog_id: int | None


@dataclass(slots=True)
class SearchScan:
    scope: tuple
    recordings: dict = field(default_factory=dict)
    loaded: int = 0
    total: int | None = None
    issue: str | None = None


def duration_label(seconds):
    if not seconds:
        return "—"
    minutes, elapsed = divmod(seconds, 60)
    return f"{minutes}:{elapsed:02d}"


def metadata_table(columns, rows):
    headings = "".join(f'<th scope="col">{escape(label)}</th>' for label in columns)
    body = "".join("<tr>" + "".join(
        f"<td>{escape(str(row[label])) if row.get(label) is not None else '—'}</td>"
        for label in columns
    ) + "</tr>" for row in rows)
    st.html(f'<div class="sf-table-frame" tabindex="0" aria-label="Track results">'
            f'<table class="sf-table"><thead><tr>{headings}</tr></thead><tbody>{body}</tbody></table></div>')


def select_recording(rows, ids, key):
    """Map Streamlit's positional selection to this exact list of recording IDs."""
    row_height = 36
    with st.container(key=f"mix_recordings_{key}"):
        event = st.dataframe(
            rows, key=f"recording_grid_{key}_{hash(tuple(ids))}", width="stretch",
            height=40 + row_height * len(rows), row_height=row_height, hide_index=True,
            on_select="rerun", selection_mode=("single-row", "single-cell"),
            column_config={"BPM": st.column_config.NumberColumn(format="%.1f")},
        )
    if event.selection.cells:
        position, _ = event.selection.cells[0]
    else:
        position = next(iter(event.selection.rows), -1)
    return position if 0 <= position < len(ids) else None


def _recording_table(results, key, context):
    if context == "artist":
        results = sorted(results, key=lambda match: match.track.title.casefold())
    cells = []
    for match in results:
        row, track = match.recording, match.track
        values = {"Track": track.title, "Artist": track.artist, "BPM": track.bpm, "Genre": ", ".join(track.genres[:3]),
                  "Intensity": f"{track.intensity}/5 {INTENSITY_LEVELS[track.intensity]}",
                  "Time": duration_label(row.get("duration")), "Version": row.get("version")}
        if context == "album":
            values = {"#": row["position"], **values}
        elif context == "track":
            values["Release"] = row.get("release")
        cells.append(values)
    index = select_recording(cells, [match.track.id for match in results], key)
    return results[index] if index is not None else None


def checked_recordings(rows, client, *, fetch=True, overrides=None):
    recordings = {}
    for row in rows:
        if not _DJ_MIX.search(row.get("version") or ""):
            recordings.setdefault(row["id"], row)
    queries = {Recording.from_musicbrainz(row): row for row in recordings.values()}
    verification = client.verify(queries, fetch=fetch)
    overrides = overrides if overrides is not None else store.recordings_by_mbid(recordings)
    ready = []
    seen_catalog_ids = set()
    for query, row in queries.items():
        value = verification.values.get(query)
        saved = overrides.get(row["id"])
        if mix_ready_level(value, saved.get("intensity_rating") if saved else None) is None:
            continue
        if value.catalog_id not in seen_catalog_ids:
            ready.append(MixReadyRecording(row, online_mix_track(row, value, saved), value.catalog_id))
            if value.catalog_id is not None:
                seen_catalog_ids.add(value.catalog_id)
    return ready, len(verification.checked), len(queries), verification.issue


def discover_page(offsets):
    rows, next_offsets, issue = [], {}, None
    for query, offset in offsets.items():
        try:
            batch, returned, total = _candidate_page(query, offset, limit=DISCOVERY_PAGE_SIZE)
        except RuntimeError as error:
            next_offsets[query] = offset
            issue = str(error)
        else:
            rows.extend(batch)
            if returned and offset + returned < total:
                next_offsets[query] = offset + returned
    return rows, next_offsets, issue


def _scan(scope, key, client, load_page):
    state_key = f"{key}_scan"
    scan = st.session_state.get(state_key)
    first = scan is None or scan.scope != scope
    if first:
        scan = SearchScan(scope)
    more = st.session_state.pop(f"{key}_finish", None) == scope
    if first or more:
        with st.spinner("Checking MusicBrainz recordings for BPM, genre, and intensity…"):
            scan.issue = checked_recordings(scan.recordings.values(), client, overrides={})[3] if scan.loaded else None
            while not scan.issue and (scan.total is None or scan.loaded < scan.total):
                if not more and scan.loaded >= mb.RECORDING_PAGE_SIZE:
                    break
                try:
                    batch, returned, total = load_page(scan.loaded)
                except RuntimeError as error:
                    scan.issue = str(error)
                    break
                scan.total = max(scan.loaded + returned, total)
                if not returned:
                    if scan.loaded < scan.total:
                        scan.issue = "MusicBrainz returned fewer recordings than it reported. You can retry the remaining results."
                    break
                for row in batch:
                    scan.recordings.setdefault(row["id"], row)
                scan.loaded += returned
                _, _, _, scan.issue = checked_recordings(batch, client, overrides={})
            st.session_state[state_key] = scan

    ready, checked, eligible, _ = checked_recordings(scan.recordings.values(), client, fetch=False)
    total = scan.total if scan.total is not None else scan.loaded
    partial_results = scan.total is None or scan.loaded < total or checked < eligible
    if scan.loaded or total:
        st.caption(f"{len(ready):,} mix-ready · {checked:,} checked with Sonovault · "
                   f"{scan.loaded:,} of {total:,} MusicBrainz recordings loaded")
    if scan.issue:
        st.warning(scan.issue)
    if partial_results:
        st.caption("Search is incomplete. More recordings can still qualify.")

        def finish_search():
            st.session_state[f"{key}_finish"] = scope

        st.button(
            "Check all remaining matches", key=f"{key}_continue", on_click=finish_search,
            help="Each new Sonovault lookup uses a credit. An artist's discography can exceed the monthly allowance.",
        )
    elif not ready and not total:
        st.info("No MusicBrainz recordings match this search.")
    elif not ready:
        st.info("No matching recordings have the BPM, genre, and intensity needed for mixing.")
    return ready


def _album_label(album):
    return " · ".join(filter(None, (album["title"], album["artist"], album["date"][:4], album["type"])))


def _edition_label(edition):
    count = edition["count"]
    return " · ".join(filter(None, (edition["date"], edition["country"], edition["format"],
                                    f"{count} {'track' if count == 1 else 'tracks'}" if count else None,
                                    edition["id"][:6])))


def _browse_album(query, artist, key, client):
    with st.spinner("Searching albums…"):
        albums = {album["id"]: album for album in _albums(query, artist)}
    if not albums:
        st.info("No albums found. Try another title or artist.")
        return []
    album_id = st.selectbox("Album", list(albums), format_func=lambda identifier: _album_label(albums[identifier]),
                            key=f"{key}_album_{hash((query, artist))}")
    with st.spinner("Finding editions…"):
        editions = {edition["id"]: edition for edition in _editions(album_id)}
    if not editions:
        st.info("MusicBrainz has no editions for this album.")
        return []
    with st.expander("Release edition"):
        edition_id = st.selectbox("Edition", list(editions), format_func=lambda identifier: _edition_label(editions[identifier]),
                                  key=f"{key}_{album_id}_edition")

    def load_edition(offset):
        rows = _edition_tracks(edition_id)
        return rows[offset:], len(rows) - offset, len(rows)

    return _scan((client.scope, "album", edition_id), key, client, load_edition)


def _artist_label(artist):
    details = artist.get("disambiguation") or (artist.get("area") or {}).get("name") or artist.get("country")
    return " · ".join(filter(None, (artist["name"], details)))


def _browse_artist(query, key, client):
    with st.spinner("Searching artists…"):
        artists = {artist["id"]: artist for artist in _artists(query)}
    if not artists:
        st.info("No artists found. Try another spelling.")
        return []
    artist_id = st.selectbox("Artist", list(artists), format_func=lambda identifier: _artist_label(artists[identifier]),
                             key=f"{key}_artist_{hash(query)}")
    title = st.text_input("Track title (optional)", placeholder="Find a song by this artist",
                          key=f"{key}_{artist_id}_title", max_chars=120).strip()
    page = partial(_artist_page, artist_id, artists[artist_id]["name"], title=title)
    return _scan((client.scope, "artist", artist_id, title), key, client, page)


def musicbrainz_results(query, key, client):
    if client is None:
        st.info("Connect Sonovault in the sidebar to show mix-ready MusicBrainz recordings.")
        return None
    mode_col, filter_col = st.columns([3, 1], vertical_alignment="bottom")
    mode = mode_col.radio("Search by", ("Track", "Artist", "Album"), horizontal=True, key=f"{key}_mode")
    artist = album = ""
    if mode != "Artist":
        with filter_col.popover("Filters", icon=":material/tune:"):
            artist = st.text_input("Artist filter", key=f"{key}_{mode}_artist_filter", max_chars=120).strip()
            if mode == "Track":
                album = st.text_input("Album filter", key=f"{key}_album_filter", max_chars=120).strip()

    try:
        if mode == "Track" and (query or artist or album):
            scope = (client.scope, "track", query, artist, album)
            ready = _scan(scope, key, client, lambda offset: _recordings(query, artist, album=album, offset=offset))
        elif mode == "Artist" and query:
            ready = _browse_artist(query, key, client)
        elif mode == "Album" and query:
            ready = _browse_album(query, artist, key, client)
        else:
            return None
    except RuntimeError as error:
        st.warning(str(error))
        return None
    if ready:
        seen = st.session_state.setdefault("verified_musicbrainz_recordings", {})
        seen.update((match.track.id, match.recording) for match in ready)
        st.caption("Select a track directly in the table.")
        return _recording_table(ready, key, mode.lower())
