"""Search, compare, and plan transitions with local and online recordings."""

from dataclasses import dataclass, field
from html import escape
from os import getenv

import psycopg
import streamlit as st

import app.db as db
import app.local_catalog as local_catalog
import app.local_search as local_search
import app.musicbrainz as musicbrainz
import app.studio_store as store
from app.mixing import (
    GENRE_WEIGHT, INTENSITY_LEVELS, INTENSITY_WEIGHT, TEMPO_WEIGHT, camelot, discovery_genres, find_routes,
    is_vocal_only, rank_tracks, transition_fit,
)
from app.online_search import (
    checked_recordings, discover_page, duration_label, metadata_table, musicbrainz_results, select_recording,
)
from app.sonovault import CACHE_TTL, Sonovault, mix_ready_tracks


RESULT_SIZES = (25, 50, 100, 200)


@dataclass(slots=True)
class Discovery:
    scope: tuple
    offsets: dict
    recordings: dict = field(default_factory=dict)
    issue: str | None = None


def heading(title, description):
    st.html(f'<div class="sf-intro"><h1>{escape(title)}</h1><p>{escape(description)}</p></div>')


def recording_label(row):
    return f"{row['title']} · {row['artist']}"


def search_box(key, label, placeholder, *, hide_label=False):
    query = st.session_state.get(f"{key}_query", "")
    field_key = f"{key}_field"
    if field_key not in st.session_state:
        st.session_state[field_key] = query
    with st.form(key, border=False):
        text_col, button_col = st.columns([4, 1], vertical_alignment="bottom")
        text = text_col.text_input(label, key=field_key, max_chars=120, placeholder=placeholder,
                                   icon=":material/search:", label_visibility="collapsed" if hide_label else "visible")
        if button_col.form_submit_button("Search", type="primary", width="stretch"):
            query = text.strip()
            st.session_state[f"{key}_query"] = query
    return query


def search_results(term, key, client, local):
    if local:
        return local_search.results(term, f"{key}_local")
    return musicbrainz_results(term, f"{key}_musicbrainz", client)


def selected_tracks(recordings, client, local, *, fetch=True):
    if local:
        return local_search.selected_tracks(recordings), None
    matches, _, _, issue = checked_recordings(recordings, client, fetch=fetch)
    return matches, issue


def track_picker(label, key, client, *, local=False):
    choice_key = f"{key}_choice"
    revision_key = f"{key}_revision"
    chosen = st.session_state.get(choice_key)
    if chosen and ("track_id" in chosen) == local:
        selected, action = st.columns([4, 1], vertical_alignment="center")
        selected.markdown(f"**{label}**")
        selected.text(recording_label(chosen))

        def clear():
            st.session_state.pop(choice_key, None)
            st.session_state[revision_key] = st.session_state.get(revision_key, 0) + 1

        action.button("Change track", key=f"{key}_change", on_click=clear)
        return chosen

    term = search_box(key, f"Find {label.lower()}", "Title, artist, or album")
    results_key = f"{key}_{st.session_state.get(revision_key, 0)}"
    match = search_results(term, results_key, client, local)
    if match:
        st.session_state[choice_key] = match.recording
        st.rerun()
    return None


def start_route(recording):
    st.session_state["page"] = "Transition Route"
    st.session_state["studio_route_from_choice"] = recording


def add_to_draft(active, current, recordings, message):
    try:
        store.append_recordings(active["set_id"], current, recordings)
    except psycopg.Error as error:
        st.error(db.write_error(error))
    else:
        st.session_state["notice"] = ("success", message)
        st.rerun()


def add_selected(active, current, match, key):
    if not active or active["status"] != "DRAFT" or match is None:
        return
    recording = match.recording
    if "track_id" in recording:
        in_draft = recording["track_id"] in current
    else:
        saved = store.recordings_by_mbid([recording["id"]]).get(recording["id"])
        in_draft = saved is not None and saved["track_id"] in current
    label = "Already in draft" if in_draft else "Add to draft"
    if st.button(label, type="primary", key=key, disabled=in_draft):
        add_to_draft(active, current, (recording,), "Track added to the draft.")


def add_draft_track(active, current, client=None, *, local=False):
    st.subheader("Add a track")
    key = f"studio_builder_track_{active['set_id']}"
    term = search_box(key, "Find track to add", "Title, artist, or album")
    actions = st.container()
    match = search_results(term, key, client, local)
    if match is not None:
        with actions:
            st.caption(f"Selected · {recording_label(match.recording)}")
            add_selected(active, current, match, f"{key}_add")


def draft_mix_metadata(rows, client):
    if not rows or client is None:
        return rows
    catalog = store.get_tracks(row["track_id"] for row in rows)
    tracks, issue = mix_ready_tracks(catalog, client, fetch=True)
    if issue:
        st.caption(issue)
    return [{**row, "tempo_bpm": tracks[row["track_id"]].bpm, "musical_key": tracks[row["track_id"]].key}
            if row["track_id"] in tracks else row for row in rows]


def search_tracks(client, *, local=False, active=None, current=()):
    description = ("Find tracks with BPM and genre by title, artist, or album." if local else
                   "Find mix-ready MusicBrainz recordings by track, artist, or album.")
    heading("Track search", description)
    term = search_box("studio_search", "Search tracks", "e.g. One More Time Daft Punk", hide_label=True)
    actions = st.container()
    match = search_results(term, "studio_search_results", client, local)
    if match:
        recording = match.recording
        with actions:
            st.caption(f"Selected · {recording_label(recording)}")
            if local:
                add_selected(active, current, match, "studio_local_add")
                st.button("Plan route from this track", on_click=start_route, args=(recording,))
                return
            with st.form(f"studio_save_{recording['id']}", border=False):
                with st.expander("Override BPM or key (optional)"):
                    left, right = st.columns(2)
                    bpm = left.number_input("BPM", min_value=40.0, max_value=250.0, value=None, step=0.1)
                    key = right.text_input("Musical key", placeholder="e.g. A minor or 8A", max_chars=40).strip()
                save_col, source_col = st.columns([1, 3])
                saved = save_col.form_submit_button("Save for mixes", type="primary")
            source_col.link_button("Open on MusicBrainz", recording["url"])
            if saved:
                if key and camelot(key) is None:
                    st.warning("Use a musical key such as A minor, F# major, or 8A.")
                else:
                    store.save_recording(recording, bpm, key or None)
                    st.success("Recording saved for mixes.")


@st.cache_resource(ttl=CACHE_TTL, max_entries=16, show_spinner=False)
def _mix_metadata_client(api_key):
    return Sonovault(api_key)


@st.cache_resource(show_spinner=False)
def _local_sonovault_state():
    return {}


def sonovault_connection():
    env_key = getenv("SETFLOW_SONOVAULT_API_KEY", "").strip()
    local = st.get_option("server.address") in {"127.0.0.1", "::1", "localhost"}
    state = _local_sonovault_state() if local else st.session_state
    key_name = "studio_sonovault_key"
    saved_key = state.get(key_name, "")
    status = "Key set" if env_key or saved_key else "Set up"
    with st.popover(f"Sonovault · {status}", width="stretch"):
        if env_key:
            st.caption("Using the API key configured in your environment.")
        elif saved_key:
            st.caption("API key set for all tabs while SetFlow is running." if local else "API key set for this session.")
            if st.button("Disconnect", key="studio_sonovault_disconnect"):
                removed_key = state.pop(key_name, None)
                if removed_key:
                    _mix_metadata_client.clear(removed_key)
                st.rerun()
        else:
            if local:
                st.caption("Connect once for all tabs while SetFlow is running.")
            with st.form("studio_sonovault_connect", clear_on_submit=True, border=False):
                entered = st.text_input("Sonovault API key", type="password", autocomplete="off", max_chars=300).strip()
                if st.form_submit_button("Connect"):
                    if entered:
                        state[key_name] = entered
                        st.rerun()
                    st.info("Enter your Sonovault API key.")
            st.link_button("Get a free API key", "https://sonovault.now/docs#quickstart")
    key = env_key or saved_key
    return _mix_metadata_client(key) if key else None


def sonovault_label(track):
    return "Sonovault " + ", ".join(track.sonovault_fields) if track.sonovault_fields else ""


def intensity_label(track):
    level = track.intensity
    if level is None:
        return "Intensity unknown"
    if track.intensity_rating is not None:
        source = "rated"
    elif track.audio_energy is not None:
        source = "audio energy"
    else:
        source = "estimated from genre"
    return f"{INTENSITY_LEVELS[level]} {level}/5 ({source})"


def rate_intensity(matches, key):
    tracks = {match.track.id: match for match in matches}
    options = [None, *INTENSITY_LEVELS]
    with st.popover("Rate intensity"):
        track_id = st.selectbox("Recording", list(tracks), format_func=lambda identifier: recording_label(tracks[identifier].recording),
                                key=f"{key}_recording_{hash(tuple(tracks))}")
        saved = tracks[track_id].track.intensity_rating
        rating = st.selectbox("Dance-floor intensity", options, index=options.index(saved),
                              format_func=lambda value: f"{value} · {INTENSITY_LEVELS[value]}" if value else "Automatic",
                              key=f"{key}_{track_id}_rating")
        if st.button("Save rating", key=f"{key}_save", disabled=rating == saved):
            try:
                store.rate_recording(tracks[track_id].recording, rating)
            except psycopg.Error as error:
                st.error(db.write_error(error))
            else:
                st.session_state["notice"] = ("success", "Intensity rating updated.")
                st.rerun()


def prepare_comparison(recording):
    st.session_state["studio_next_view"] = "Compare two tracks"
    st.session_state["studio_compare_choice"] = recording


def compare_tracks(anchor, client, *, local=False):
    target = track_picker("Track to compare", "studio_compare", client, local=local)
    if not target:
        return
    with st.spinner("Checking BPM and genre for both recordings…"):
        matches, issue = selected_tracks((anchor, target), client, local)
    if issue:
        st.warning(issue)
    if len(matches) < 2:
        st.info("Choose two different tracks with BPM and genre.")
        return
    tracks = [match.track for match in matches]
    fit = transition_fit(*tracks)
    columns = ("Track", "BPM", "Genre", "Intensity") if local else ("Track", "BPM", "Key", "Genre", "Intensity")
    metadata_table(columns,
                   ({"Track": f"{track.title} · {track.artist}", "BPM": f"{track.bpm:g}", "Key": track.key,
                     "Genre": ", ".join(track.genres), "Intensity": intensity_label(track)} for track in tracks))
    st.metric("Mix fit", f"{fit.score}/100")
    st.caption(fit.reason)
    rate_intensity(matches, "studio_compare_intensity")


def discovery_scope(matches, client, key):
    queries = musicbrainz.discovery_queries(discovery_genres(match.track for match in matches))
    signature = (client.scope, tuple(match.track.id for match in matches), queries)
    discovery = st.session_state.get(key)
    if discovery is None or discovery.scope != signature:
        discovery = Discovery(signature, dict.fromkeys(queries, 0))
        st.session_state[key] = discovery
    return discovery


def search_candidates(discovery):
    with st.spinner("Searching MusicBrainz for tracks in related styles…"):
        rows, discovery.offsets, discovery.issue = discover_page(discovery.offsets)
    for row in rows:
        discovery.recordings.setdefault(row["id"], row)


def candidate_pool(discovery, endpoints, client, *, current=(), recent=False, fetch=True):
    saved = {row["external_id"]: row for row in store.saved_recordings()}
    eligible = store.saved_recordings(exclude=current, recent=recent) if current or recent else saved.values()
    ignored = set(saved).difference(row["external_id"] for row in eligible)
    endpoint_ids = {match.track.id for match in endpoints}
    seen = st.session_state.setdefault("verified_musicbrainz_recordings", {})
    rows = dict(discovery.recordings)
    for identifier, row in seen.items():
        rows.setdefault(identifier, row)
    for identifier, row in saved.items():
        rows.setdefault(identifier, store.musicbrainz_recording(row))
    allowed = [row for identifier, row in rows.items() if identifier not in ignored and identifier not in endpoint_ids
               and not is_vocal_only(row["title"], row.get("version"))]
    endpoint_credits = {(match.track.title.casefold(), match.track.artist.casefold()) for match in endpoints}
    endpoint_catalog_ids = {match.catalog_id for match in endpoints if match.catalog_id is not None}
    with st.spinner("Checking candidates with Sonovault…"):
        matches, checked, total, issue = checked_recordings(allowed, client, fetch=fetch)
    seen.update((match.track.id, match.recording) for match in matches)
    unique = {}
    for match in matches:
        credit = match.track.title.casefold(), match.track.artist.casefold()
        if credit not in endpoint_credits and match.catalog_id not in endpoint_catalog_ids:
            unique.setdefault(credit, match)
    return list(unique.values()), checked, total, issue


def recommendation_table(scored, matches, key):
    rows = [{"Track": track.title, "Artist": track.artist, "Mix fit": fit.score, "BPM": track.bpm,
             "Genre": ", ".join(track.genres), "Intensity": intensity_label(track), "Match details": fit.reason,
             "Time": duration_label(matches[track.id].recording.get("duration"))} for track, fit in scored]
    ids = [track.id for track, _ in scored]
    index = select_recording(rows, ids, key)
    return matches[ids[index]] if index is not None else None


def next_track(active, current, client, *, local=False):
    heading("Next track", "Choose a recording to find a compatible next track.")
    if not local and client is None:
        st.info("Connect Sonovault in the sidebar to find mix-ready recordings.")
        return
    selected = track_picker("Current track", "studio_anchor", client, local=local)
    if not selected:
        return
    view = st.radio("Next Track view", ("Recommendations", "Compare two tracks"), horizontal=True,
                    key="studio_next_view", label_visibility="collapsed")
    if view == "Compare two tracks":
        compare_tracks(selected, client, local=local)
        return
    anchors, issue = selected_tracks((selected,), client, local)
    if issue:
        st.warning(issue)
    if not anchors:
        st.info("Choose a current track with BPM and genre.")
        return
    anchor, = anchors
    st.button("Plan route from this track", on_click=start_route, args=(anchor.recording,))
    if not local:
        discovery = discovery_scope(anchors, client, "studio_next_discovery")
        if st.button("Find more tracks online", disabled=not discovery.offsets, key="studio_next_discover"):
            search_candidates(discovery)
        if discovery.issue:
            st.warning(discovery.issue)
    genre_col, rank_col, limit_col = st.columns([1.5, 1.2, 1])
    ranking = rank_col.selectbox("Rank by", ["Mix fit", "Tempo match"])
    limit = limit_col.selectbox("Results", RESULT_SIZES, index=1, key="studio_next_size")
    cross_col, recent_col = st.columns(2)
    cross = cross_col.checkbox("Cross-genre only", key="studio_next_cross")
    recent = recent_col.checkbox("Skip tracks played in the last three completed sets", value=True, key="studio_next_recent")
    if local:
        candidates = [local_search.from_catalog(row) for row in
                      local_catalog.candidates((anchor.track,), exclude=current, recent=recent)]
    else:
        candidates, _, _, issue = candidate_pool(discovery, anchors, client, current=current, recent=recent)
        if issue:
            st.warning(issue)
    genres = sorted({tag for match in candidates for tag in match.track.genres}, key=str.casefold)
    genre = genre_col.selectbox("Genre", [None, *genres], format_func=lambda tag: tag or "All genres")
    choices = {match.track.id: match for match in candidates
               if (genre is None or genre in match.track.genres)
               and (not cross or match.track.genres[0] != anchor.track.genres[0])}
    scored = rank_tracks(anchor.track, (match.track for match in choices.values()), limit, tempo_only=ranking == "Tempo match")
    if not scored:
        st.info("Adjust the filters to look for more matches." if local else
                "Use Find more tracks online to look for candidates, or adjust the filters.")
        return
    actions = st.container()
    st.caption(f"{len(scored):,} recommendations from {len(choices):,} mix-ready candidates")
    match = recommendation_table(scored, choices, "studio_next")
    if match:
        with actions:
            st.caption(f"Selected · {recording_label(match.recording)}")
            add_selected(active, current, match, "studio_next_add")
            st.button("Compare this match", on_click=prepare_comparison, args=(match.recording,))


def render_route(route):
    legs = []
    for i, track in enumerate(route.tracks):
        label = "Start" if i == 0 else "Destination" if i == len(route.tracks) - 1 else f"Bridge {i}"
        genre = ", ".join(track.genres[:2])
        details = escape(" · ".join(filter(None, (track.artist, genre, f"{track.bpm:g} BPM",
                                                  intensity_label(track), track.key, sonovault_label(track)))))
        match = ""
        if i:
            fit = route.fits[i - 1]
            style, label_prefix = (" sf-edge-weak", "Low fit · ") if fit.score < 60 else ("", "")
            match = f'<div class="sf-edge{style}"><b>{fit.score}/100</b> {label_prefix}{escape(fit.reason)}</div>'
        legs.append(f'<li>{match}<div class="sf-leg"><span>{label}</span><strong>{escape(track.title)}</strong><small>{details}</small></div></li>')
    st.html('<ol class="sf-route">' + "".join(legs) + "</ol>")


def append_route(active, current, matches):
    if not active or active["status"] != "DRAFT":
        return
    path = tuple(match.recording for match in matches)
    if current:
        saved = {row["track_id"]: row["external_id"] for row in store.get_tracks(current)}
        if path[0]["id"] != saved.get(current[-1]) or any(row["id"] in saved.values() for row in path[1:]):
            st.caption("To append this route, choose a draft that ends with the starting recording and has room for the remaining tracks.")
            return
        path = path[1:]
    if st.button("Append route to draft", type="primary"):
        add_to_draft(active, current, path, "Transition route appended to the draft.")


def route_planner(active, current, client, *, local=False):
    description = ("Choose two tracks and find bridge tracks in the local catalog." if local else
                   "Choose two tracks and find live MusicBrainz recordings to link them.")
    heading("Transition route", description)
    if not local and client is None:
        st.info("Connect Sonovault in the sidebar to plan a MusicBrainz route.")
        return
    controls = st.container()
    start_tab, destination_tab = st.tabs(("Starting track", "Destination track"))
    with start_tab:
        source = track_picker("Starting track", "studio_route_from", client, local=local)
    with destination_tab:
        target = track_picker("Destination track", "studio_route_to", client, local=local)
    with controls:
        st.caption(" → ".join(recording["title"] if recording else label
                              for recording, label in ((source, "Choose a starting track"), (target, "Choose a destination"))))
        steps_col, action = st.columns([1, 1], vertical_alignment="bottom")
        steps = steps_col.number_input("Transitions", min_value=1, max_value=12, value=3, step=1)
        build = action.button("Build route", type="primary", width="stretch", disabled=not source or not target)
    if not source or not target:
        return

    signature = ("local" if local else client.scope, source["id"], target["id"], steps)
    active_signature = st.session_state.get("studio_style_route")
    if not build and active_signature != signature:
        return
    st.session_state["studio_style_route"] = signature
    endpoints, issue = selected_tracks((source, target), client, local, fetch=build)
    if issue:
        st.warning(issue)
    if len(endpoints) < 2:
        st.info("Choose two different tracks with BPM and genre.")
        return
    start, finish = endpoints
    candidates = []
    if steps > 1 and local:
        with st.spinner("Finding bridge tracks…"):
            candidates = [local_search.from_catalog(row) for row in
                          local_catalog.candidates((start.track, finish.track), steps=steps, exclude=current)]
        st.caption(f"{len(candidates):,} local bridge candidates")
    elif steps > 1:
        discovery = discovery_scope(endpoints, client, "studio_route_discovery")
        search_more = st.button("Search more live tracks", key="studio_route_more", disabled=not discovery.offsets)
        if search_more or (build and not discovery.recordings):
            search_candidates(discovery)
        if discovery.issue:
            st.warning(discovery.issue)
        candidates, checked, total, issue = candidate_pool(discovery, endpoints, client, fetch=build or search_more)
        if issue:
            st.warning(issue)
        online_count = sum(match.track.id in discovery.recordings for match in candidates)
        st.caption(f"{len(candidates):,} mix-ready bridge candidates · {online_count:,} found in live search · "
                   f"{checked:,} of {total:,} candidate recordings checked")

    routes = find_routes(start.track, finish.track, (match.track for match in candidates), steps)
    if not routes:
        if local:
            st.info("There are too few distinct bridge tracks near these tempos. Try fewer transitions.")
        elif issue:
            st.info(f"This route needs {steps - 1} bridge tracks. Choose fewer transitions to use the {len(candidates)} verified candidates.")
        else:
            st.info("There are too few distinct mix-ready bridge tracks. Search more live tracks or choose fewer transitions.")
        return
    choice = st.radio("Route", range(len(routes)), format_func=lambda i: f"Route {i + 1} · {routes[i].score}/100",
                      horizontal=True, key=f"studio_route_options_{hash(signature)}")
    route = routes[choice]
    st.caption(f"Mix fit uses {TEMPO_WEIGHT:.0%} tempo, {GENRE_WEIGHT:.0%} genre, and {INTENSITY_WEIGHT:.0%} intensity.")
    st.caption(f"Average fit {route.score}/100 · Weakest transition {min(fit.score for fit in route.fits)}/100")
    render_route(route)
    catalog = {match.track.id: match for match in (*endpoints, *candidates)}
    matches = [catalog[track.id] for track in route.tracks]
    rate_intensity(matches, "studio_route_intensity")
    append_route(active, current, matches)
