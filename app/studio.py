"""Search, compare, and plan transitions in the DJ catalog."""

from html import escape

import psycopg
import streamlit as st

from app import db, studio_store as store
from app.mixing import MixTrack, camelot, find_routes, rank_tracks
from app.musicbrainz import search_recordings


SOURCES = {None: "Full catalog", "curated": "DJ picks", "archive": "Free Music Archive", "musicbrainz": "Saved from MusicBrainz"}
RESULT_SIZES = (25, 50, 100, 200)


def heading(title, description):
    st.html(f'<div class="sf-intro"><h1>{escape(title)}</h1><p>{escape(description)}</p></div>')


def record_label(row):
    return f"{row['title']} · {row['artist_name']}"


def source_picker(label, key, *, default=0):
    return st.selectbox(label, list(SOURCES), index=default, format_func=SOURCES.__getitem__, key=key)


def genre_picker(genres, key):
    return st.selectbox("Genre", [None, *genres], format_func=lambda value: genres.get(value, "All genres"), key=key)


def track_picker(label, key, defaults=(), *, search_first=False):
    term = st.text_input(f"Find {label.lower()}", placeholder="Title or artist", key=f"{key}_search", max_chars=120).strip()
    if search_first and not term:
        return None
    if term or not defaults:
        results, _, _ = store.search(text=term, per_page=28, count=False)
    else:
        results = defaults
    choices = {row["track_id"]: row for row in results}
    selected = st.selectbox(label, list(choices), index=0 if choices else None,
                            format_func=lambda track_id: f"{record_label(choices[track_id])} · #{track_id}",
                            placeholder="No matching tracks", key=f"{key}_pick")
    return choices.get(selected)


def start_route(track_id):
    st.session_state["page"] = "Transition Route"
    st.session_state["studio_route_seed"] = track_id
    st.session_state.pop("studio_route_from_search", None)
    st.session_state.pop("studio_route_from_pick", None)


def duration_label(seconds):
    if not seconds:
        return "—"
    minutes, elapsed = divmod(seconds, 60)
    return f"{minutes}:{elapsed:02d}"


def result_table(rows, key, scored=None):
    if not rows:
        return None
    cells = []
    for index, row in enumerate(rows):
        values = {"Track": row["title"], "Artist": row["artist_name"], "Genre": ", ".join(row.get("genres") or ()),
                  "BPM": row.get("tempo_bpm"), "Key": row.get("musical_key"),
                  "Time": duration_label(row.get("duration_seconds")), "Catalog": SOURCES[row["catalog_kind"]],
                  "Link": row["source_url"]}
        if scored is not None:
            fit = scored[index][1]
            values.update({"Mix fit": fit.score, "Match details": fit.reason})
        cells.append(values)
    order = (["Track", "Artist", "Mix fit", "Match details", "BPM", "Key", "Genre", "Time", "Catalog", "Link"]
             if scored is not None else ["Track", "Artist", "Genre", "BPM", "Key", "Time", "Catalog", "Link"])
    selection = st.dataframe(
        cells, key=key, width="stretch", height=min(650, 43 + 35 * len(cells)), hide_index=True,
        on_select="rerun", selection_mode="single-row", column_order=order,
        column_config={
            "Track": st.column_config.TextColumn(width="medium"),
            "Artist": st.column_config.TextColumn(width="medium"),
            "BPM": st.column_config.NumberColumn(format="%.1f"),
            "Link": st.column_config.LinkColumn("Source", display_text="Open ↗"),
            "Mix fit": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%d"),
        },
    )
    selected = selection.selection.rows
    return rows[selected[0]] if selected and 0 <= selected[0] < len(rows) else None


def add_to_draft(active, current, track_ids, message):
    try:
        db.replace_draft_tracks(active["set_id"], current, (*current, *track_ids))
    except psycopg.Error as error:
        st.error(db.write_error(error))
    else:
        st.session_state["notice"] = ("success", message)
        st.rerun()


def selection_action(selected, active, current, key):
    if not active or active["status"] != "DRAFT":
        return
    already_in_draft = selected is not None and selected["track_id"] in current
    label = "Already in draft" if already_in_draft else "Add selected track"
    if st.button(label, type="primary", key=key, disabled=selected is None or already_in_draft):
        add_to_draft(active, current, (selected["track_id"],), "Track added to the draft.")


@st.cache_data(ttl=1200, show_spinner=False, max_entries=48)
def online_results(title, artist):
    return search_recordings(title, artist)


def online_lookup():
    st.subheader("Find a recording on MusicBrainz")
    with st.form("studio_online_form", border=False):
        title_col, artist_col = st.columns(2)
        title = title_col.text_input("Recording title", placeholder="e.g. Around the World", max_chars=120).strip()
        artist = artist_col.text_input("Artist", placeholder="e.g. Daft Punk", max_chars=120).strip()
        submitted = st.form_submit_button("Search MusicBrainz", type="primary")
    if submitted:
        st.session_state["studio_online_records"] = []
        if max(len(title), len(artist)) < 2:
            st.info("Enter at least two characters to search.")
        else:
            with st.spinner("Searching MusicBrainz…"):
                try:
                    st.session_state["studio_online_records"] = online_results(title, artist)
                except RuntimeError as error:
                    st.warning(str(error))
                else:
                    if not st.session_state["studio_online_records"]:
                        st.info("No recordings found. Try a shorter title or the artist’s name.")
    results = st.session_state.get("studio_online_records", [])
    if not results:
        return
    by_id = {row["id"]: row for row in results}
    labels = {row["id"]: f"{row['title']} · {row['artist']} · {row['release'] or row['year'] or 'Recording'} · {duration_label(row['duration'])} · {row['id'][:6]}"
              for row in results}
    selected = st.selectbox("Recording", list(by_id), format_func=labels.__getitem__, key="studio_online_choice")
    recording = by_id[selected]
    st.link_button("View recording details", recording["url"])
    with st.form(f"studio_save_online_{selected}", border=False):
        left, right = st.columns(2)
        bpm = left.number_input("Your BPM measurement (optional)", min_value=40.0, max_value=250.0, value=None, step=0.1)
        key = right.text_input("Musical key (optional)", placeholder="e.g. A minor or 8A", max_chars=40)
        if st.form_submit_button("Save to library", type="primary"):
            if key.strip() and camelot(key) is None:
                st.warning("Use a musical key such as A minor, F# major, or 8A.")
                return
            store.save_recording(recording, bpm, key.strip() or None)
            st.success(f"Saved {recording['title']}. You can now find it by title in any track picker.")


def library(genres, active, current):
    heading("Track library", "Search recordings, find a version, and add it to your set.")
    counts = store.counts()
    st.html('<div class="sf-stat-grid">' + "".join(
        f'<div class="sf-stat"><strong>{counts[key]:,}</strong><span>{label}</span></div>'
        for key, label in (("total", "Tracks"), ("tempo", "With BPM"), ("picks", "DJ picks"))
    ) + "</div>")
    catalog_tab, lookup_tab = st.tabs(["Catalog", "Online lookup"])
    with catalog_tab:
        with st.form("studio_catalog_form", border=False):
            text_col, genre_col, source_col = st.columns([2.5, 1.2, 1.2])
            with text_col:
                text = st.text_input("Search tracks", placeholder="Title or artist", max_chars=120)
            with genre_col:
                genre = genre_picker(genres, "studio_library_genre")
            with source_col:
                source = source_picker("Catalog", "studio_library_source")
            low_col, high_col, rows_col, action = st.columns([1, 1, 1, 1.2], vertical_alignment="bottom")
            low = low_col.number_input("Min BPM", min_value=40.0, max_value=250.0, value=None, step=1.0)
            high = high_col.number_input("Max BPM", min_value=40.0, max_value=250.0, value=None, step=1.0)
            size = rows_col.selectbox("Rows per page", RESULT_SIZES, index=2)
            submitted = action.form_submit_button("Search", type="primary", width="stretch")
        if submitted and low is not None and high is not None and low > high:
            st.warning("Max BPM must be at least Min BPM.")
        elif submitted:
            st.session_state["studio_library_filters"] = dict(text=text, genre=genre, source=source, low=low, high=high, per_page=size)
            st.session_state["studio_library_page"] = 0
            st.session_state["studio_library_search_id"] = st.session_state.get("studio_library_search_id", 0) + 1
        filters = st.session_state.get("studio_library_filters", {"per_page": 100})
        rows, total, page = store.search(**filters, page=st.session_state.get("studio_library_page", 0))
        if rows:
            count_col, previous, following = st.columns([3, 1, 1], vertical_alignment="center")
            per_page = filters["per_page"]
            count_col.caption(f"{page * per_page + 1:,}–{page * per_page + len(rows):,} of {total:,} tracks")
            if previous.button("Previous", disabled=page == 0, width="stretch"):
                st.session_state["studio_library_page"] = page - 1
                st.rerun()
            if following.button("Next page", disabled=(page + 1) * per_page >= total, width="stretch"):
                st.session_state["studio_library_page"] = page + 1
                st.rerun()
            search_id = st.session_state.get("studio_library_search_id", 0)
            chosen = result_table(rows, f"studio_tracks_{page}_{search_id}")
            add_col, route_col = st.columns(2)
            with add_col:
                selection_action(chosen, active, current, "studio_library_add")
            with route_col:
                st.button("Plan route from selected track", disabled=chosen is None, on_click=start_route,
                          args=(chosen["track_id"] if chosen else None,))
        else:
            st.info("No tracks match. Clear a filter or look up the recording online.")
    with lookup_tab:
        online_lookup()


def ordered_tracks(current):
    rows = {row["track_id"]: row for row in store.get_tracks(current)}
    return [rows[track_id] for track_id in reversed(current) if track_id in rows]


def next_track(genres, active, current):
    heading("Next track", "Find compatible recordings across genres by tempo and musical key.")
    row = track_picker("Current track", "studio_anchor", ordered_tracks(current))
    if not row:
        return
    anchor = MixTrack.from_row(row)
    details = [anchor.artist, f"{anchor.bpm:g} BPM" if anchor.bpm else "BPM unavailable", anchor.key or "Key unavailable"]
    anchor_col, route_col = st.columns([3, 1], vertical_alignment="center")
    anchor_col.html(f'<div class="sf-anchor"><strong>{escape(anchor.title)}</strong><span>{escape(" · ".join(details))}</span></div>')
    route_col.button("Plan route from this track", on_click=start_route, args=(anchor.id,), width="stretch")
    first, second, third, fourth = st.columns([1.25, 1.3, 1.2, 1])
    with first:
        genre = genre_picker(genres, "studio_next_genre")
    with second:
        source = source_picker("Candidate catalog", "studio_next_source", default=1)
    ranking = third.selectbox("Rank by", ["Mix fit", "Tempo match"])
    limit = fourth.selectbox("Results", RESULT_SIZES, index=1, key="studio_next_size")
    cross_col, recent_col = st.columns(2)
    cross = cross_col.checkbox("Cross-genre only", key="studio_next_cross", disabled=not anchor.genres)
    recent = recent_col.checkbox("Skip tracks played in the last three completed sets", value=True, key="studio_next_recent")
    st.caption("Mix fit gives the most weight to tempo, then harmonic key. Half-time and double-time matches count across genres.")
    rows = store.candidates(genre, source, (*current, anchor.id), recent)
    if cross and anchor.genres:
        rows = [candidate for candidate in rows if candidate["genres"] and candidate["genres"][0] != anchor.genres[0]]
    scored = rank_tracks(anchor, map(MixTrack.from_row, rows), limit, tempo_only=ranking == "Tempo match")
    if not scored:
        st.info("No candidates match. Try a broader catalog or genre.")
        return
    lookup = {candidate["track_id"]: candidate for candidate in rows}
    st.caption(f"{len(scored):,} results from {len(rows):,} candidates")
    signature = (anchor.id, genre, source, ranking, limit, cross, recent, current)
    selected = result_table([lookup[track.id] for track, _ in scored], f"studio_next_{hash(signature)}", scored)
    selection_action(selected, active, current, "studio_next_add")


def render_route(route):
    legs = []
    for i, track in enumerate(route.tracks):
        label = "Start" if i == 0 else "Destination" if i == len(route.tracks) - 1 else f"Bridge {i}"
        tempo = f"{track.bpm:g} BPM" if track.bpm else "BPM unavailable"
        details = escape(f"{track.artist} · {tempo} · {track.key or 'Key unavailable'}")
        match = ""
        if i:
            fit = route.fits[i - 1]
            style, label_prefix = (" sf-edge-weak", "Low fit · ") if fit.score < 50 else ("", "")
            match = f'<div class="sf-edge{style}"><b>{fit.score}/100</b> {label_prefix}{escape(fit.reason)}</div>'
        legs.append(f'<li>{match}<div class="sf-leg"><span>{label}</span><strong>{escape(track.title)}</strong><small>{details}</small></div></li>')
    st.html('<ol class="sf-route">' + "".join(legs) + "</ol>")


def route_planner(active, current):
    heading("Transition route", "Choose a destination and find the tracks that can get you there.")
    left, right = st.columns(2)
    seed = st.session_state.get("studio_route_seed")
    starting_choices = ordered_tracks(current)
    if seed is not None:
        starting_choices = store.get_tracks((seed,)) + [row for row in starting_choices if row["track_id"] != seed]
    with left:
        source = track_picker("Starting track", "studio_route_from", starting_choices)
    with right:
        target = track_picker("Destination track", "studio_route_to", search_first=True)
    steps_col, scope_col, action_col = st.columns([1, 1.5, 1], vertical_alignment="bottom")
    steps = steps_col.number_input("Transitions", min_value=1, max_value=12, value=3, step=1)
    with scope_col:
        scope = st.selectbox("Bridge catalog", [None, "curated"], format_func=SOURCES.__getitem__, key="studio_route_scope")
    build = action_col.button("Build route", type="primary", width="stretch", disabled=not source or not target)
    st.caption("Direct transition with no bridge tracks." if steps == 1 else
               f"{steps - 1} {'bridge track' if steps == 2 else 'bridge tracks'} between start and destination.")
    if not source or not target:
        return
    start, end = MixTrack.from_row(source), MixTrack.from_row(target)
    signature = (start.id, end.id, steps, scope, current)
    if build:
        st.session_state.pop("studio_routes", None)
        if start.id == end.id:
            st.warning("Choose a different destination track.")
            return
        with st.spinner("Finding transition routes…"):
            rows = [] if steps == 1 else store.candidates(source=scope, exclude=(*current, start.id, end.id))
            routes = find_routes(start, end, map(MixTrack.from_row, rows), steps)
        st.session_state["studio_routes"] = (signature, routes)
    saved = st.session_state.get("studio_routes")
    if saved is None or saved[0] != signature:
        return
    routes = saved[1]
    if not routes:
        st.info("There are too few distinct bridge tracks with BPM. Use the full catalog or fewer transitions.")
        return
    choice = st.radio("Route", range(len(routes)), format_func=lambda i: f"Route {i + 1} · {routes[i].score}/100",
                      horizontal=True, key=f"studio_route_option_{hash(signature)}")
    route = routes[choice]
    st.caption(f"Average fit {route.score}/100 · Weakest transition {min(fit.score for fit in route.fits)}/100")
    render_route(route)
    if active and active["status"] == "DRAFT":
        route_ids = tuple(track.id for track in route.tracks)
        to_add = route_ids[1:] if current else route_ids
        can_add = (not current or current[-1] == start.id) and not set(current).intersection(to_add)
        if can_add:
            if st.button("Append route to draft", type="primary"):
                add_to_draft(active, current, to_add, "Transition route appended to the draft.")
        else:
            st.caption("Start from the last track in your draft and choose a destination outside that draft to append a route.")
