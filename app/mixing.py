"""Tempo and key scoring shared by next-track results and transition routes."""

from dataclasses import dataclass
from functools import lru_cache
from heapq import nsmallest
import re


MINOR_WHEEL = (8, 3, 10, 5, 0, 7, 2, 9, 4, 11, 6, 1)
MAJOR_WHEEL = (11, 6, 1, 8, 3, 10, 5, 0, 7, 2, 9, 4)
NOTE_PITCH = dict(zip("CDEFGAB", (0, 2, 4, 5, 7, 9, 11), strict=True))
TEMPO_WEIGHT = 0.76
FULL_TEMPO_LOSS = 18
WEAKEST_LEG_WEIGHT = 1.2
PEAK_TEMPO_WEIGHT = 0.12


@dataclass(frozen=True, slots=True)
class MixTrack:
    id: int
    title: str
    artist: str
    bpm: float | None = None
    key: str | None = None
    genres: tuple[str, ...] = ()
    kind: str = "curated"

    @classmethod
    def from_row(cls, row):
        return cls(row["track_id"], row["title"], row["artist_name"], row.get("tempo_bpm"),
                   row.get("musical_key"), tuple(row.get("genres") or ()), row.get("catalog_kind", "curated"))


@dataclass(frozen=True, slots=True)
class Fit:
    loss: float
    tempo_gap: float | None
    tempo_label: str
    key_label: str

    @property
    def score(self):
        return round(100 * (1 - self.loss))

    @property
    def reason(self):
        return f"{self.tempo_label} · {self.key_label}"


@dataclass(frozen=True, slots=True)
class Route:
    tracks: tuple[MixTrack, ...]
    fits: tuple[Fit, ...]

    @property
    def score(self):
        return round(100 * (1 - sum(fit.loss for fit in self.fits) / len(self.fits)))


@lru_cache(maxsize=160)
def camelot(value):
    if not value:
        return None
    text = value.strip().replace("♯", "#").replace("♭", "b")
    code = re.fullmatch(r"(1[0-2]|[1-9])([AB])", text, re.IGNORECASE)
    if code:
        return int(code[1]), code[2].upper()
    note = re.fullmatch(r"([A-G])([#b]?)[\s-]*(minor|min|m|major|maj)", text, re.IGNORECASE)
    if not note:
        return None
    accidental = {"#": 1, "b": -1, "": 0}[note[2].lower()]
    pitch = (NOTE_PITCH[note[1].upper()] + accidental) % 12
    if note[3].lower() in {"m", "min", "minor"}:
        return MINOR_WHEEL.index(pitch) + 1, "A"
    return MAJOR_WHEEL.index(pitch) + 1, "B"


def tempo_alignment(start, end):
    if not start or not end:
        return None, 1, "BPM unavailable"
    factor = min((1, 0.5, 2), key=lambda n: abs(start - end * n) / max(start, end * n) + (0.006 if n != 1 else 0))
    gap = 100 * abs(start - end * factor) / max(start, end * factor)
    grid = {0.5: "double-time", 2: "half-time"}.get(factor)
    label = f"{gap:.1f}% tempo gap{f' at {grid}' if grid else ''}"
    return gap, factor, label


def harmonic_fit(source, destination):
    left, right = camelot(source), camelot(destination)
    if left is None or right is None:
        return 0.45, "Key unavailable"
    if left == right:
        return 0, "Same key"
    if left[0] == right[0]:
        return 0.10, "Relative keys"
    if left[1] == right[1] and (left[0] - right[0]) % 12 in {1, 11}:
        return 0.18, "Adjacent keys"
    return 1.0, "Key change"


def transition_fit(source, destination):
    gap, factor, tempo = tempo_alignment(source.bpm, destination.bpm)
    tempo_loss = 0.66 if gap is None else min(gap / FULL_TEMPO_LOSS + (0.025 if factor != 1 else 0), 1)
    key_loss, key = harmonic_fit(source.key, destination.key)
    genre_loss = 0 if any(tag in destination.genres for tag in source.genres) else 1
    return Fit(TEMPO_WEIGHT * tempo_loss + 0.20 * key_loss + 0.04 * genre_loss, gap, tempo, key)


def rank_tracks(anchor, candidates, limit, *, tempo_only=False):
    scored = [(track, transition_fit(anchor, track)) for track in candidates if track.id != anchor.id]

    def rank(item):
        track, fit = item
        loss = fit.tempo_gap if tempo_only and fit.tempo_gap is not None else (float("inf") if tempo_only else fit.loss)
        return loss, track.kind != "curated", track.artist.casefold(), track.title.casefold(), track.id

    return nsmallest(limit, scored, key=rank)


def find_routes(start, target, candidates, steps, *, limit=3):
    """Find fixed-length routes with a bounded beam and a distinct track at each step."""
    if not 1 <= steps <= 12 or start.id == target.id:
        raise ValueError("Choose two different tracks and 1–12 transitions.")
    if steps == 1:
        return [Route((start, target), (transition_fit(start, target),))]

    pool = {track.id: track for track in candidates if track.bpm and track.id not in {start.id, target.id}}
    if len(pool) < steps - 1:
        return []
    picks = [track for track in pool.values() if track.kind != "archive"]
    left_bpm, right_bpm = start.bpm or target.bpm, target.bpm or start.bpm
    if left_bpm and right_bpm:
        _, factor, _ = tempo_alignment(left_bpm, right_bpm)
        right_bpm *= factor

    @lru_cache(maxsize=82_000)
    def edge(left, right):
        return transition_fit(left, right)

    @lru_cache(maxsize=4_096)
    def remaining_fit(tail, transitions):
        if transitions == 1:
            fit = edge(tail, target)
            return fit.loss, fit.loss, fit.tempo_gap or 0.0
        if target.bpm is None:
            return 0.0, 0.0, 0.0
        gap = edge(tail, target).tempo_gap
        # Estimate the tempo cost of splitting the remaining gap evenly across the remaining legs.
        leg_gap = 100 * (1 - (1 - gap / 100) ** (1 / transitions))
        leg_loss = TEMPO_WEIGHT * min(leg_gap / FULL_TEMPO_LOSS, 1)
        return transitions * leg_loss, leg_loss, leg_gap

    paths = [((start,), (), 0.0, 0.0, 0.0)]
    for step in range(1, steps):
        share = step / steps
        bpm = left_bpm * (right_bpm / left_bpm) ** share if left_bpm else None
        reference = MixTrack(0, "", "", bpm, target.key if share >= 0.5 else start.key,
                             (*start.genres, *target.genres))
        nearby = nsmallest(96, pool.values(), key=lambda track: (transition_fit(reference, track).loss, track.id))
        options = {track.id: track for track in (*picks, *nearby)}

        def extend():
            for tracks, fits, total, worst, peak_gap in paths:
                used = {member.id for member in tracks}
                for track in options.values():
                    if track.id not in used:
                        fit = edge(tracks[-1], track)
                        yield ((*tracks, track), (*fits, fit), total + fit.loss,
                               max(worst, fit.loss), max(peak_gap, fit.tempo_gap or 0.0))

        def route_cost(path):
            tracks, _, total, worst, peak_gap = path
            remaining_total, remaining_worst, remaining_gap = remaining_fit(tracks[-1], steps - step)
            return (total + remaining_total + WEAKEST_LEG_WEIGHT * max(worst, remaining_worst)
                    + PEAK_TEMPO_WEIGHT * max(peak_gap, remaining_gap))

        paths = nsmallest(24, extend(), key=route_cost)
        if not paths:
            return []

    return [Route((*tracks, target), (*fits, edge(tracks[-1], target))) for tracks, fits, _, _, _ in paths[:limit]]
