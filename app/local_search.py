"""Selectable search results and mix metadata from the local catalog."""

import streamlit as st

from app import local_catalog, studio_store
from app.mixing import MixTrack
from app.online_search import MixReadyRecording, duration_label, select_recording


PAGE_SIZE = 200


def from_catalog(row):
    recording = {"id": row["external_id"], "track_id": row["track_id"], "title": row["title"],
                 "artist": row["artist_name"], "duration": row["duration_seconds"], "url": row["source_url"]}
    return MixReadyRecording(recording, MixTrack.from_row(row), row["track_id"])


def selected_tracks(recordings):
    ids = list(dict.fromkeys(row["track_id"] for row in recordings))
    rows = {row["track_id"]: row for row in studio_store.get_tracks(ids)}
    return [from_catalog(rows[identifier]) for identifier in ids
            if identifier in rows and rows[identifier]["tempo_bpm"] and rows[identifier]["genres"]]


def results(term, key):
    mode_col, filter_col = st.columns([4, 1], vertical_alignment="bottom")
    mode = mode_col.radio("Search by", ("Track", "Artist", "Album"), horizontal=True, key=f"{key}_mode")
    with filter_col.popover("Filter", icon=":material/tune:"):
        within = st.text_input("Track title" if mode == "Artist" else "Artist",
                               key=f"{key}_{mode}_within", max_chars=120).strip()
    if not term:
        return None
    scope = (term, mode, within)
    page_key = f"{key}_page_{hash(scope)}"
    page = st.session_state.get(page_key, 1)
    rows = local_catalog.search(term, mode, within, limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE)
    if not rows and page > 1:
        st.session_state.pop(page_key, None)
        rows = local_catalog.search(term, mode, within, limit=PAGE_SIZE)
        page = 1
    if not rows:
        st.info("No local tracks match this search.")
        return None
    total = rows[0]["total"]
    if total > PAGE_SIZE:
        st.number_input("Results page", min_value=1, max_value=(total + PAGE_SIZE - 1) // PAGE_SIZE,
                        value=page, key=page_key)
        st.caption(f"Showing {(page - 1) * PAGE_SIZE + 1:,}–{(page - 1) * PAGE_SIZE + len(rows):,} of {total:,} tracks")
    else:
        st.caption(f"{total:,} {'track' if total == 1 else 'tracks'}")
    table = [{"Track": row["title"], "Artist": row["artist_name"], "Album": row["album"] or None,
              "BPM": row["tempo_bpm"], "Genre": ", ".join(row["genres"][:3]),
              "Time": duration_label(row["duration_seconds"])} for row in rows]
    index = select_recording(table, [row["track_id"] for row in rows], key)
    return from_catalog(rows[index]) if index is not None else None
