"""Streamlit entry point for browsing, ordering, and comparing tracks."""

from collections import Counter
from datetime import UTC, datetime
from html import escape
from pathlib import Path

import altair as alt
import psycopg
import streamlit as st

import app.db as db
import app.local_catalog as local_catalog
import app.studio as studio
import app.studio_store as studio_store

PAGES = ("Library", "Set Builder", "Next Track", "Analytics")
STUDIO_PAGES = ("Search", "Next Track", "Transition Route", "Set Builder", "Analytics")
LIBRARY_LIMIT = 40
NEXT_LIMIT = 10
TRACK_COLUMNS = (
    ("title", "Track"), ("artist_name", "Artist"), ("genres", "Genres"),
    ("tempo_bpm", "BPM"), ("energy", "Energy"),
)
ORDER_COLUMNS = (("position", "Position"), *TRACK_COLUMNS[:2], *TRACK_COLUMNS[3:])
DJ_COLUMNS = (*TRACK_COLUMNS[:-1], ("musical_key", "Key"), ("source_url", "Source"))
DJ_ORDER_COLUMNS = (("position", "Position"), *DJ_COLUMNS[:2], *DJ_COLUMNS[3:])
LOCAL_ORDER_COLUMNS = (("position", "Position"), *TRACK_COLUMNS[:-1])
FORMATS = {
    "position": ".0f", "tempo_bpm": ".1f", "energy": ".2f", "distance": ".4f",
    "bpm_gap": ".1f", "average_rating": ".2f", "play_count": ".0f",
    "transition_count": ".0f", "rating_count": ".0f",
}


def heading(title, description):
    st.html(f'<div class="sf-intro"><h1>{escape(title)}</h1><p>{escape(description)}</p></div>')


def table(rows, columns, empty="No results found."):
    if not rows:
        st.info(empty)
        return

    def cell(key, value):
        if value is None:
            return "—"
        if key == "genres":
            return escape(", ".join(value)) or "—"
        if key == "source_url" and value.startswith("https://"):
            return f'<a href="{escape(value, quote=True)}" target="_blank" rel="noopener noreferrer">Open source</a>'
        if key in FORMATS:
            return f"{value:{FORMATS[key]}}"
        return escape(str(value))

    headings = "".join(
        f'<th scope="col" class="{"sf-number" if key in FORMATS else ""}">{escape(label)}</th>'
        for key, label in columns
    )
    body = "".join(
        "<tr>" + "".join(
            f'<td class="{"sf-number" if key in FORMATS else ""}">{cell(key, row.get(key))}</td>'
            for key, _ in columns
        ) + "</tr>"
        for row in rows
    )
    st.html(f'<div class="sf-table-frame" tabindex="0" aria-label="Track results"><table class="sf-table"><thead><tr>{headings}</tr></thead><tbody>{body}</tbody></table></div>')


def track_label(track):
    return f"{track['title']} · {track['artist_name']}"


def set_label(dj_set):
    if dj_set["performed_at"]:
        date = dj_set["performed_at"].strftime("%b %d, %Y")
        return f"{dj_set['set_name']} · {date}"
    return dj_set["set_name"]


def option_labels(items, label_for):
    labels = {item_id: label_for(item) for item_id, item in items.items()}
    counts = Counter(labels.values())
    return {item_id: f"{label} · #{item_id}" if counts[label] > 1 else label for item_id, label in labels.items()}


def remember_working_set():
    st.session_state["active_set_id"] = st.session_state["working_set"]


def set_notice(kind, message):
    st.session_state["notice"] = (kind, message)


def save_order(set_id, expected, desired, message):
    try:
        db.replace_draft_tracks(set_id, expected, desired)
    except psycopg.Error as error:
        set_notice("error", db.write_error(error))
    else:
        set_notice("success", message)


def add_track(set_id, expected, picker):
    track_id = st.session_state.get(picker)
    if track_id is not None:
        save_order(set_id, expected, (*expected, track_id), "Track added to the draft.")


def change_order(set_id, expected, picker, offset):
    track_id = st.session_state.get(picker)
    if track_id not in expected:
        return
    desired = list(expected)
    old_position = desired.index(track_id)
    if offset == 0:
        desired.pop(old_position)
        save_order(set_id, expected, desired, "Track removed from the draft.")
        return
    new_position = old_position + offset
    if 0 <= new_position < len(desired):
        desired[old_position], desired[new_position] = desired[new_position], desired[old_position]
        save_order(set_id, expected, desired, "Track order saved.")


def complete_set(set_id, expected):
    try:
        db.complete_set(set_id, expected)
    except psycopg.Error as error:
        set_notice("error", db.write_error(error))
    else:
        set_notice("success", "Set completed. Its order is now read-only.")


def render_add_controls(rows, active, current_order, key):
    if not active or active["status"] != "DRAFT":
        st.caption("Choose or create a draft in Set Builder to add a track.")
        return
    candidates = {row["track_id"]: row for row in rows if row["track_id"] not in current_order}
    if not candidates:
        st.caption("All these tracks are already in the active draft.")
        return
    picker = f"add_picker_{key}_{active['set_id']}"
    select, action = st.columns([4, 1.4], vertical_alignment="bottom")
    labels = option_labels(candidates, track_label)
    select.selectbox("Track to add", list(labels), format_func=labels.__getitem__, key=picker)
    action.button(
        "Add to draft", key=f"add_{key}", type="primary", use_container_width=True,
        on_click=add_track, args=(active["set_id"], current_order, picker),
    )


def filter_inputs(genres, prefix, *, defaults=None, show_energy=True):
    defaults = defaults or {}
    cols = st.columns([1.3, 1, 1, 1, 1] if show_energy else [1.8, 1, 1])
    options = [None, *genres]
    default_genre = defaults.get("genre_id")
    chosen_genre = cols[0].selectbox(
        "Genre", options, index=options.index(default_genre) if default_genre in options else 0,
        format_func=lambda genre_id: genres.get(genre_id, "All genres"), key=f"{prefix}_genre",
    )
    return {
        "genre_id": chosen_genre,
        "min_bpm": cols[1].number_input("Min BPM", min_value=1.0, value=defaults.get("min_bpm"), step=1.0, key=f"{prefix}_min_bpm"),
        "max_bpm": cols[2].number_input("Max BPM", min_value=1.0, value=defaults.get("max_bpm"), step=1.0, key=f"{prefix}_max_bpm"),
        "min_energy": cols[3].number_input("Min energy", min_value=0.0, max_value=1.0, value=defaults.get("min_energy"), step=0.05, key=f"{prefix}_min_energy") if show_energy else None,
        "max_energy": cols[4].number_input("Max energy", min_value=0.0, max_value=1.0, value=None, step=0.05, key=f"{prefix}_max_energy") if show_energy else None,
    }


def valid_bounds(values):
    for field, label in (("bpm", "BPM"), ("energy", "energy")):
        minimum, maximum = values[f"min_{field}"], values[f"max_{field}"]
        if minimum is not None and maximum is not None and minimum > maximum:
            st.warning(f"Enter a maximum {label} greater than or equal to the minimum.")
            return False
    return True


def library(genres, active, current_order, dj_catalog):
    heading("Track library", "Filter by genre and tempo to find tracks for your draft." if dj_catalog else
            "Filter the catalog by genre, tempo, and energy to find tracks for your draft.")
    with st.form("library_filters", border=False):
        left, right = st.columns(2)
        title = left.text_input("Track title", placeholder="Search titles")
        artist = right.text_input("Artist", placeholder="Search artists")
        filters = filter_inputs(genres, "library", show_energy=not dj_catalog)
        exclude_recent = st.checkbox("Exclude tracks played in the last 3 completed sets")
        st.form_submit_button("Search library", type="primary")
    if not valid_bounds(filters):
        return
    if exclude_recent:
        filters["as_of"] = datetime.now(UTC)
    rows = db.query(
        "q2_recent" if exclude_recent else "q1_library",
        with_sources=dj_catalog, **filters, title=title.strip() or None, artist=artist.strip() or None, limit=LIBRARY_LIMIT,
    )
    st.subheader("Matching tracks")
    if len(rows) == LIBRARY_LIMIT:
        st.caption(f"Showing the first {LIBRARY_LIMIT} matches. Narrow the filters to refine the list.")
    else:
        st.caption(f"{len(rows)} {'track' if len(rows) == 1 else 'tracks'} found")
    if rows:
        render_add_controls(rows, active, current_order, "library")
    table(rows, DJ_COLUMNS if dj_catalog else TRACK_COLUMNS, "No tracks match these filters.")


def builder(active, tracks, current_order, dj_catalog, *, studio_mode=False, client=None, local=False):
    heading("Set builder", "Arrange an ordered draft and complete it when the running order is ready.")
    with st.expander("New draft", expanded=active is None):
        with st.form("new_draft", clear_on_submit=True, border=False):
            name_col, venue_col = st.columns(2)
            name = name_col.text_input("Set name", max_chars=120)
            venue = venue_col.text_input("Venue (optional)", max_chars=120)
            if st.form_submit_button("Create draft", type="primary"):
                if not name.strip():
                    st.warning("Enter a name for the draft.")
                else:
                    try:
                        new_id = db.create_draft(name.strip(), venue.strip() or None)
                    except psycopg.Error as error:
                        st.error(db.write_error(error))
                    else:
                        st.session_state["pending_set_id"] = new_id
                        set_notice("success", "Draft created.")
                        st.rerun()
    if not active:
        st.info("Create a draft or choose a set from the sidebar.")
        return

    st.subheader(active["set_name"], anchor=False)
    st.caption(f"{len(tracks)} {'track' if len(tracks) == 1 else 'tracks'}")
    empty = "This draft is empty." if studio_mode else "This draft is empty. Add tracks from Library or Next Track."
    if local:
        catalog = {row["track_id"]: row["genres"] for row in studio_store.get_tracks(current_order)}
        tracks = [{**row, "genres": catalog.get(row["track_id"], ())} for row in tracks]
    elif studio_mode and active["status"] == "DRAFT":
        tracks = studio.draft_mix_metadata(tracks, client)
    columns = LOCAL_ORDER_COLUMNS if local else DJ_ORDER_COLUMNS if dj_catalog else ORDER_COLUMNS
    table(tracks, columns, empty)
    if active["status"] == "COMPLETED":
        st.info("This completed set is read-only. Its progression is available in Analytics.")
        return
    if len(tracks) < 2:
        st.caption("Add at least two tracks before completing the set.")
    if tracks:
        picker = f"edit_track_{active['set_id']}"
        labels = option_labels({row["track_id"]: row for row in tracks}, track_label)
        selected = st.selectbox("Track to edit", list(labels), format_func=labels.__getitem__, key=picker)
        slot = current_order.index(selected)
        up, down, remove = st.columns(3)
        for col, label, offset, disabled in (
            (up, "Move up", -1, slot == 0),
            (down, "Move down", 1, slot == len(tracks) - 1),
            (remove, "Remove track", 0, False),
        ):
            col.button(label, disabled=disabled, use_container_width=True,
                       on_click=change_order, args=(active["set_id"], current_order, picker, offset))
    st.button("Complete set", type="primary", disabled=len(tracks) < 2,
              on_click=complete_set, args=(active["set_id"], current_order),
              help="Completing the set records its performance time and locks the running order.")
    if studio_mode:
        studio.add_draft_track(active, current_order, client, local=local)


def next_track(genres, active, tracks, current_order, dj_catalog):
    heading("Next track", "Compare tracks by catalog similarity, mix constraints, or both." if dj_catalog else
            "Compare tracks by musical features, set constraints, or both.")
    default_genre = next((genre_id for genre_id, name in genres.items() if name == "Electronic"), None)
    original_defaults = {"genre_id": default_genre, "min_bpm": 122.0, "max_bpm": 128.0, "min_energy": 0.70}
    alternate = st.text_input("Find an anchor track", placeholder="Search the library by title").strip()
    anchors = {track["track_id"]: track for track in reversed(tracks)} if not alternate else {}
    if alternate or not anchors:
        anchor_filters = dict.fromkeys(("genre_id", "min_bpm", "max_bpm", "min_energy", "max_energy"))
        if not alternate and not dj_catalog:
            anchor_filters.update(original_defaults)
        for row in db.query("q1_library", title=alternate or None, artist=None, limit=25, **anchor_filters):
            anchors.setdefault(row["track_id"], row)
    if not anchors:
        st.info("No anchor tracks found. Search for a title in your catalog.")
        return
    labels = option_labels(anchors, track_label)
    anchor_id = st.selectbox("Current track", list(labels), format_func=labels.__getitem__,
                             key=f"anchor_{active['set_id'] if active else 'catalog'}")
    anchor = db.anchor(anchor_id, with_sources=dj_catalog)
    if not anchor:
        st.warning("That anchor is no longer in the catalog.")
        return
    tempo = anchor["tempo_bpm"]
    bpm = f"{tempo:.1f} BPM" if tempo is not None else "BPM unavailable"
    details = [bpm]
    if dj_catalog:
        if anchor.get("listed_bpm") is not None and anchor["listed_bpm"] != tempo:
            details.append(f"{anchor['listed_bpm']:g} BPM at half-time")
        if anchor.get("musical_key"):
            details.append(anchor["musical_key"])
        defaults = {"genre_id": anchor["genre_id"]}
        if tempo is not None:
            defaults.update(min_bpm=max(1.0, tempo - 6), max_bpm=tempo + 6)
    else:
        details.append(f"{anchor['energy']:.2f} energy" if anchor["energy"] is not None else "Energy unavailable")
        defaults = original_defaults
    detail_text = escape(" · ".join(details))
    st.html(f'<div class="sf-anchor"><strong>{escape(anchor["title"])}</strong><span>{detail_text}</span></div>')

    with st.form("next_filters", border=False):
        prefix = f"next_{anchor_id}" if dj_catalog else "next"
        filters = filter_inputs(genres, prefix, defaults=defaults, show_energy=not dj_catalog)
        exclude_recent = st.checkbox("Exclude tracks played in the last 3 completed sets", value=True, key="next_exclude_recent")
        st.form_submit_button("Apply constraints", type="primary")
    bounds_valid = valid_bounds(filters)
    common = {"anchor_id": anchor_id, "set_id": active["set_id"] if active and active["status"] == "DRAFT" else None, "limit": NEXT_LIMIT}
    constrained = dict(common, **filters, exclude_recent=exclude_recent, as_of=datetime.now(UTC))
    tabs = st.tabs(["Hybrid", "Similarity", "Structured"])
    if dj_catalog:
        st.caption("Catalog similarity uses genre, tempo when available, and track duration.")
    mode_specs = (
        ("q8_hybrid", "Applies your constraints, then ranks by cosine distance. Lower is closer.", constrained, ("distance", "Distance")),
        ("q8_similarity", "Ranks by cosine distance across the catalog. The anchor and tracks in the draft are excluded.", common, ("distance", "Distance")),
        ("q8_structured", "Applies your constraints and sorts by tempo gap." if dj_catalog else
         "Applies your constraints and sorts by tempo gap, then energy gap when available.", constrained, ("bpm_gap", "BPM gap")),
    )
    for tab, (query, description, params, metric) in zip(tabs, mode_specs):
        with tab:
            st.caption(description)
            if query != "q8_similarity" and not bounds_valid:
                st.info("Correct the constraints to see these results.")
                continue
            if query != "q8_structured" and not anchor["has_vector"]:
                st.info("This track has incomplete audio features. Choose Structured or select a different anchor.")
                continue
            if query == "q8_structured" and anchor["tempo_bpm"] is None and (filters["min_bpm"] is None or filters["max_bpm"] is None):
                st.info("Enter a minimum and maximum BPM to search from this anchor.")
                continue
            rows = db.query(query, with_sources=dj_catalog, **params)
            if rows:
                if len(rows) < NEXT_LIMIT:
                    st.caption(f"{len(rows)} eligible {'candidate' if len(rows) == 1 else 'candidates'} of {NEXT_LIMIT} requested")
                render_add_controls(rows, active, current_order, query)
            table(rows, (*(DJ_COLUMNS if dj_catalog else TRACK_COLUMNS), metric), "No candidates match this request.")


def plot_progression(tracks, field, title, color):
    points = []
    segment = 0
    for track in tracks:
        if track[field] is None:
            segment += 1
        else:
            points.append({"track": track["title"], "position": track["position"], "value": float(track[field]), "segment": segment})
    st.markdown(f"**{title}**")
    if not points:
        st.info(f"No {title.lower()} measurements for this set.")
        return
    scale = alt.Scale(domain=[0, 1]) if field == "energy" else alt.Scale(zero=False)
    chart = (
        alt.Chart(alt.Data(values=points))
        .mark_line(color=color, point=True, strokeWidth=2.5)
        .encode(
            x=alt.X("position:Q", title="Track position", axis=alt.Axis(tickMinStep=1, format="d"),
                    scale=alt.Scale(domain=[1, max(2, tracks[-1]["position"])])),
            y=alt.Y("value:Q", title=title, scale=scale),
            detail="segment:N",
            tooltip=[alt.Tooltip("position:Q", title="Position"), alt.Tooltip("track:N", title="Track"),
                     alt.Tooltip("value:Q", title=title, format=".2f")],
        )
        .properties(height=210)
    )
    st.altair_chart(chart, use_container_width=True)


def analytics(active, dj_catalog):
    heading("Set analytics", "See how a set develops and which tracks or transitions recur in completed sets.")
    progression_tab, plays_tab = st.tabs(["Set progression", "Play history"])
    with progression_tab:
        name = st.text_input("Find a completed set", placeholder="Search set names").strip()
        saved = {dj_set["set_id"]: dj_set for dj_set in db.find_completed_sets(name)}
        if active and not name:
            saved = {active["set_id"]: active, **saved}
        if not saved:
            st.info("No matching sets. Complete a draft or try a different search.")
        else:
            labels = option_labels(saved, set_label)
            set_id = st.selectbox("Set to analyze", list(labels), format_func=labels.__getitem__)
            tracks = db.query("q4_progression", with_sources=dj_catalog, set_id=set_id)
            if tracks and dj_catalog:
                plot_progression(tracks, "tempo_bpm", "BPM", "#477731")
            elif tracks:
                bpm, energy = st.columns(2)
                with bpm:
                    plot_progression(tracks, "tempo_bpm", "BPM", "#477731")
                with energy:
                    plot_progression(tracks, "energy", "Energy", "#65529b")
            table(tracks, DJ_ORDER_COLUMNS if dj_catalog else ORDER_COLUMNS, "This set has no tracks yet.")
    with plays_tab:
        left, right = st.columns(2)
        with left:
            st.subheader("Most-played tracks")
            table(db.query("q3_most_played", limit=12), (*TRACK_COLUMNS[:2], ("play_count", "Plays")))
        with right:
            st.subheader("Common transitions")
            table(db.query("q5_pairs", limit=12), (("from_title", "From"), ("to_title", "To"), ("transition_count", "Plays")))
        st.subheader("Genre transition ratings")
        st.caption("Average over recorded ratings. Genre pairs require at least five ratings.")
        table(db.query("q6_genre_ratings", min_ratings=5, limit=12), (
            ("from_genre", "From"), ("to_genre", "To"), ("rating_count", "Ratings"), ("average_rating", "Average"),
        ), "No genre pairs have five recorded ratings yet.")
        if not dj_catalog:
            st.subheader("Never-played tracks")
            table(db.query("q7_never_played", limit=12), TRACK_COLUMNS, "Every track appears in a completed set.")


def main():
    st.set_page_config(page_title="SetFlow", layout="wide", initial_sidebar_state="expanded")
    st.html(Path(__file__).with_name("style.css"))
    try:
        sets = {dj_set["set_id"]: dj_set for dj_set in db.working_sets()}
        dj_catalog = db.is_dj_catalog()
        studio_mode = dj_catalog and studio_store.ready()
        has_local_catalog = studio_mode and local_catalog.available()
        genre_options = {} if dj_catalog else {row["genre_id"]: row["genre_name"] for row in db.genres()}
    except psycopg.Error:
        heading("SetFlow", "DJ set planning and track discovery")
        st.error("SetFlow couldn't open its catalog. Check SETFLOW_DSN and run the database setup in the README.")
        return
    if dj_catalog and not studio_mode:
        heading("SetFlow", "DJ set planning and track discovery")
        st.info("Import the local catalog or run scripts.expand_catalog with --online-only to enable search.")
        return

    with st.sidebar:
        st.html('<div class="sf-brand"><span class="sf-mark" aria-hidden="true"></span>SetFlow</div>')
        pages = STUDIO_PAGES if studio_mode else PAGES
        if st.session_state.get("page") not in pages:
            st.session_state.pop("page", None)
        page = st.radio("Workspace", pages, label_visibility="collapsed", key="page")
        st.divider()
        pending_set = st.session_state.pop("pending_set_id", None)
        default_set = next((set_id for set_id, dj_set in sets.items() if dj_set["status"] == "DRAFT"), None)
        labels = {None: "Choose a set", **option_labels(sets, set_label)}
        active_id = st.session_state.get("active_set_id", default_set)
        if pending_set in sets:
            active_id = pending_set
        if active_id not in labels:
            active_id = default_set
        st.session_state["active_set_id"] = active_id
        st.session_state["working_set"] = active_id
        selected_set = st.selectbox(
            "Working set", list(labels), format_func=labels.__getitem__, placeholder="Choose a set",
            key="working_set", on_change=remember_working_set,
        )
        active = sets.get(selected_set)
        if active:
            status = "Draft" if active["status"] == "DRAFT" else "Completed"
            count = active["track_count"]
            st.caption(f"{status} · {count} {'track' if count == 1 else 'tracks'}")
            if active["venue"]:
                st.caption(active["venue"])
        local = False
        sonovault = None
        if studio_mode:
            sources = ("Local catalog", "MusicBrainz + Sonovault") if has_local_catalog else ("MusicBrainz + Sonovault",)
            source = st.selectbox("Track source", sources, key="studio_track_source")
            local = source == "Local catalog"
            if not local:
                sonovault = studio.sonovault_connection()

    notice = st.session_state.pop("notice", None)
    if notice:
        kind, message = notice
        if kind == "success":
            st.success(message)
        else:
            st.error(message)
    try:
        needs_draft_order = active and page != "Analytics" and (page != "Search" or local)
        tracks = db.query("q4_progression", with_sources=dj_catalog, set_id=selected_set) if needs_draft_order else []
        order = tuple(track["track_id"] for track in tracks)
        if page == "Search":
            studio.search_tracks(sonovault, local=local, active=active, current=order)
        elif studio_mode and page == "Next Track":
            studio.next_track(active, order, sonovault, local=local)
        elif page == "Transition Route":
            studio.route_planner(active, order, sonovault, local=local)
        elif page == "Library":
            library(genre_options, active, order, dj_catalog)
        elif page == "Set Builder":
            builder(active, tracks, order, dj_catalog, studio_mode=studio_mode, client=sonovault, local=local)
        elif page == "Next Track":
            next_track(genre_options, active, tracks, order, dj_catalog)
        else:
            analytics(active, dj_catalog)
    except psycopg.Error:
        st.error("SetFlow couldn't read the requested data. Check the database connection and setup.")


main()
