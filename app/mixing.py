"""Score tempo, genre, and dance-floor intensity for DJ transitions."""

from dataclasses import dataclass
from functools import lru_cache
from heapq import nsmallest
import re


MINOR_WHEEL = (8, 3, 10, 5, 0, 7, 2, 9, 4, 11, 6, 1)
MAJOR_WHEEL = (11, 6, 1, 8, 3, 10, 5, 0, 7, 2, 9, 4)
NOTE_PITCH = dict(zip("CDEFGAB", (0, 2, 4, 5, 7, 9, 11), strict=True))
TEMPO_WEIGHT = 0.40
GENRE_WEIGHT = 0.30
INTENSITY_WEIGHT = 0.30
FULL_TEMPO_LOSS = 18
FULL_INTENSITY_LOSS = 3
UNKNOWN_INTENSITY_LOSS = 0.60
BROAD_INTENSITY_LOSS = 0.30
WEAKEST_LEG_WEIGHT = 1.5
ARTIST_REPEAT_COST = 0.12
INTENSITY_LEVELS = {1: "Chill", 2: "Warm-up", 3: "Groove", 4: "Driving", 5: "Peak-time"}
INTENSITY_STYLES = {
    1: {"ambient", "drone", "field recordings", "meditation"},
    2: {"trip hop", "downtempo", "chillout", "chill out", "chillstep", "lo fi", "lounge", "acoustic pop", "pop ballad"},
    3: {"idm", "wonky", "skweee", "glitch", "deep house", "minimal electronic", "minimal techno", "melodic house",
        "liquid drum and bass"},
    5: {"big room", "festival house", "mainstage", "brostep", "riddim", "hard techno", "hard dance", "hardstyle"},
}
GENRE_ALIASES = {
    "hip hop": "rap", "hiphop": "rap", "hip hop rap": "rap", "r and b": "rnb", "rhythm and blues": "rnb",
    "r and b soul funk": "rnb",
    "drum bass": "drum and bass", "drum n bass": "drum and bass", "dnb": "drum and bass",
    "electronic dance music": "edm", "dance edm": "edm", "electropop": "electro pop", "synthpop": "synth pop",
}
GENRE_FAMILIES = {
    "dance": {"edm", "dance", "house", "techno", "trance", "disco", "mainstage", "hardstyle", "uk garage"},
    "bass": {"dubstep", "drum and bass", "bass", "bassline", "trap", "brostep", "breakbeat", "uk garage"},
    "pop": {"pop", "hyperpop"},
    "rap": {"rap", "hip hop", "trap", "grime", "trip hop"},
    "rnb": {"rnb", "r and b", "soul"},
    "rock": {"rock", "punk", "metal"},
    "folk": {"folk", "country", "singer songwriter"},
}
DJ_CROSSOVERS = {frozenset(pair) for pair in (("dance", "bass"), ("dance", "pop"), ("dance", "rap"), ("pop", "rap"))}
SOUL_CROSSOVERS = {frozenset(pair) for pair in (("rnb", "rap"), ("rnb", "pop"))}
SEARCH_ALIASES = {
    "rap": ("hip hop", "hip-hop", "rap"),
    "rnb": ("r&b", "rhythm and blues", "soul"),
    "drum and bass": ("drum and bass", "drum & bass", "dnb"),
}
BRIDGE_GENRES = {
    ("rap", "pop"): ("pop rap", "hip hop soul", "contemporary r&b", "neo soul"),
    ("rap", "dance"): ("hip house", "dance rap", "dance pop", "uk garage"),
    ("rap", "rnb"): ("hip hop soul", "alternative r&b", "pop rap"),
    ("rnb", "pop"): ("pop soul", "neo soul", "contemporary r&b"),
    ("pop", "dance"): ("dance pop", "electropop", "synth pop"),
    ("bass", "dance"): ("bass house", "uk garage", "breakbeat"),
}
BROAD_GENRES = {"electronic", "edm", "dance", "pop", "rap", "rnb", "soul", "rock", "metal", "latin", "folk",
                "country", "jazz", "classical", "blues", "reggae", "world", "alternative", "soundtrack", "funk"}
UNCLASSIFIED_GENRES = {"", "unclassified", "uncategorized", "unknown", "other", "instrumental"}
_VOCAL_ONLY = re.compile(r"\b(?:a[\W_]*c{1,2}ap{1,2}ella|(?:isolated|only)[\W_]+vocals?|vocals?[\W_]+only|vocal[\W_]+stems?)\b",
                         re.IGNORECASE)
_ARTIST_JOIN = re.compile(r"\s+(?:feat\.?|ft\.?|featuring|with|&|vs\.?|×|x)\s+", re.IGNORECASE)


def is_vocal_only(title, version=None):
    return bool(_VOCAL_ONLY.search(title) or _VOCAL_ONLY.search(version or ""))


@dataclass(frozen=True, slots=True)
class MixTrack:
    id: int | str
    title: str
    artist: str
    bpm: float | None = None
    key: str | None = None
    genres: tuple[str, ...] = ()
    kind: str = "curated"
    sonovault_fields: tuple[str, ...] = ()
    intensity_rating: int | None = None
    version: str | None = None
    artist_ids: tuple[str, ...] = ()
    audio_energy: float | None = None

    @classmethod
    def from_row(cls, row):
        return cls(row["track_id"], row["title"], row["artist_name"], row.get("tempo_bpm"),
                   row.get("musical_key"), tuple(row.get("genres") or ()), row.get("catalog_kind", "curated"),
                   intensity_rating=row.get("intensity_rating"),
                   audio_energy=row.get("energy") if row.get("catalog_kind") == "local" else None)

    @property
    def intensity(self):
        if self.intensity_rating is not None:
            return self.intensity_rating
        if self.audio_energy is not None:
            return min(5, 1 + int(5 * self.audio_energy))
        return estimate_intensity(self.genres)

    @property
    def vocal_only(self):
        return is_vocal_only(self.title, self.version)

    @property
    def credits(self):
        names = {"name:" + part.strip().casefold() for part in _ARTIST_JOIN.split(self.artist) if part.strip()}
        return frozenset((*self.artist_ids, *names))


@dataclass(frozen=True, slots=True)
class Fit:
    loss: float
    tempo_gap: float | None
    tempo_label: str
    genre_label: str
    intensity_label: str

    @property
    def score(self):
        return round(100 * (1 - self.loss))

    @property
    def reason(self):
        return f"{self.tempo_label} · {self.genre_label} · {self.intensity_label}"


@dataclass(frozen=True, slots=True)
class Route:
    tracks: tuple[MixTrack, ...]
    fits: tuple[Fit, ...]
    artist_repeats: int = 0

    @property
    def score(self):
        return round(100 * (1 - sum(fit.loss for fit in self.fits) / len(self.fits)))

    @property
    def cost(self):
        losses = [fit.loss for fit in self.fits]
        return sum(losses) + WEAKEST_LEG_WEIGHT * max(losses) + ARTIST_REPEAT_COST * self.artist_repeats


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


@lru_cache(maxsize=4_096)
def genre_profile(genres):
    normalized = (re.sub(r"[^a-z0-9]+", " ", genre.casefold().replace("&", " and ")).strip() for genre in genres)
    tags = frozenset(GENRE_ALIASES.get(tag, tag) for tag in normalized if tag not in UNCLASSIFIED_GENRES)
    families = frozenset(family for family, styles in GENRE_FAMILIES.items()
                         if any(f" {style} " in f" {tag} " for tag in tags for style in styles))
    return tags, families


def discovery_genres(tracks):
    profiles = [genre_profile(track.genres) for track in tracks]
    groups = [tuple(dict.fromkeys(alias for tag in sorted(tags) for alias in SEARCH_ALIASES.get(tag, (tag,))))
              for tags, _ in profiles]
    if len(profiles) == 2:
        left, right = (families for _, families in profiles)
        crossovers = [genre for (a, b), genres in BRIDGE_GENRES.items()
                      if (a in left and b in right) or (b in left and a in right) for genre in genres]
        if crossovers:
            groups.insert(1, tuple(dict.fromkeys(crossovers)))
    return tuple(dict.fromkeys(group for group in groups if group))


@lru_cache(maxsize=4_096)
def genre_fit(source, destination):
    left, left_families = genre_profile(source)
    right, right_families = genre_profile(destination)
    if not left or not right:
        return 0.65, "Genre unavailable"
    shared = left & right
    styles = (left | right) - BROAD_GENRES
    shared_styles = shared - BROAD_GENRES
    if shared_styles:
        gap = 1 - len(shared_styles) / len(styles)
        return 0.35 * gap, "Partial subgenre overlap" if gap else "Shared genre"
    if shared:
        gap = 1 - len(shared) / len(left | right)
        return 0.30 + 0.24 * gap, "Broad genre overlap"
    if left_families & right_families:
        return 0.25, "Related genres"
    if any(frozenset((a, b)) in SOUL_CROSSOVERS for a in left_families for b in right_families):
        return 0.35, "Genre crossover"
    if any(frozenset((a, b)) in DJ_CROSSOVERS for a in left_families for b in right_families):
        return 0.50, "Genre crossover"
    if ((left == {"electronic"} and right_families & {"dance", "bass"})
            or (right == {"electronic"} and left_families & {"dance", "bass"})):
        return 0.60, "Broad genre match"
    return 1.0, "Different genres"


@lru_cache(maxsize=4_096)
def estimate_intensity(genres):
    tags, families = genre_profile(genres)
    described = {level for level, styles in INTENSITY_STYLES.items()
                 if any(f" {style} " in f" {tag} " for tag in tags for style in styles)}
    if 5 in described and len(described) > 1:
        return None
    if described:
        return min(described)
    if families & {"dance", "bass"}:
        return 4
    if families & {"pop", "rap", "rock", "rnb"}:
        return 3
    return None


def intensity_fit(source, destination):
    if source is None or destination is None:
        return UNKNOWN_INTENSITY_LOSS, "Intensity uncertain"
    if source == destination:
        return 0, "Similar intensity"
    movement = "rises" if destination > source else "drops"
    loss = min(abs(source - destination) / FULL_INTENSITY_LOSS, 1)
    return loss, f"Intensity {movement} {source} → {destination}"


def transition_fit(source, destination):
    gap, factor, tempo = tempo_alignment(source.bpm, destination.bpm)
    tempo_loss = 0.66 if gap is None else min(gap / FULL_TEMPO_LOSS + (0.025 if factor != 1 else 0), 1)
    genre_loss, genre = genre_fit(source.genres, destination.genres)
    intensity_loss, intensity = intensity_fit(source.intensity, destination.intensity)
    if intensity_loss == 0:
        estimates = [track for track in (source, destination)
                     if track.intensity_rating is None and track.audio_energy is None]
        if any(not genre_profile(track.genres)[0] - BROAD_GENRES for track in estimates):
            intensity_loss, intensity = BROAD_INTENSITY_LOSS, "Intensity uncertain from broad tags"
        elif estimates:
            intensity = "Similar estimated intensity"
    loss = TEMPO_WEIGHT * tempo_loss + GENRE_WEIGHT * genre_loss + INTENSITY_WEIGHT * intensity_loss
    return Fit(loss, gap, tempo, genre, intensity)


def rank_tracks(anchor, candidates, limit, *, tempo_only=False):
    scored = [(track, transition_fit(anchor, track)) for track in candidates
              if track.id != anchor.id and not track.vocal_only]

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

    pool = {track.id: track for track in candidates if track.bpm and not track.vocal_only and track.id not in {start.id, target.id}}
    if len(pool) < steps - 1:
        return []
    picks = [track for track in pool.values() if track.kind not in {"archive", "local"}]
    local = [track for track in pool.values() if track.kind == "local"]
    left_bpm, right_bpm = start.bpm or target.bpm, target.bpm or start.bpm
    if left_bpm and right_bpm:
        _, factor, _ = tempo_alignment(left_bpm, right_bpm)
        right_bpm *= factor
    left_intensity, right_intensity = start.intensity, target.intensity

    @lru_cache(maxsize=82_000)
    def edge(left, right):
        return transition_fit(left, right)

    @lru_cache(maxsize=4_096)
    def estimated_leg_loss(tail, transitions):
        if transitions == 1:
            return edge(tail, target).loss
        # Missing genre affects each handoff next to an unclassified endpoint.
        genre_loss, _ = genre_fit(tail.genres, target.genres)
        unknown_genres = sum(not genre_profile(track.genres)[0] for track in (tail, target))
        loss = GENRE_WEIGHT * genre_loss * max(1, unknown_genres) / transitions
        gap = edge(tail, target).tempo_gap
        if gap is not None:
            leg_gap = 100 * (1 - (1 - gap / 100) ** (1 / transitions))
            loss += TEMPO_WEIGHT * min(leg_gap / FULL_TEMPO_LOSS, 1)
        tail_intensity = tail.intensity
        missing_intensity = (tail_intensity, right_intensity).count(None)
        if missing_intensity:
            loss += INTENSITY_WEIGHT * UNKNOWN_INTENSITY_LOSS * missing_intensity / transitions
        else:
            intensity_gap = abs(tail_intensity - right_intensity) / transitions
            loss += INTENSITY_WEIGHT * min(intensity_gap / FULL_INTENSITY_LOSS, 1)
        return loss

    credits = {track.id: track.credits for track in (start, target, *pool.values())}
    paths = [((start,), (), 0.0, 0.0, 0)]
    for step in range(1, steps):
        share = step / steps
        bpm = left_bpm * (right_bpm / left_bpm) ** share if left_bpm else None
        intensity = left_intensity or right_intensity
        if left_intensity is not None and right_intensity is not None:
            intensity = round(left_intensity + (right_intensity - left_intensity) * share)
        reference = MixTrack(0, "", "", bpm=bpm, genres=(*start.genres, *target.genres), intensity_rating=intensity)
        nearby = nsmallest(96, pool.values(), key=lambda track: (transition_fit(reference, track).loss, track.id))
        toward_target = MixTrack(0, "", "", bpm=bpm, genres=target.genres, intensity_rating=intensity)
        from_start = MixTrack(0, "", "", bpm=bpm, genres=start.genres, intensity_rating=intensity)
        toward = nsmallest(32, local, key=lambda track: (transition_fit(toward_target, track).loss, track.id))
        departure = nsmallest(32, local, key=lambda track: (transition_fit(from_start, track).loss, track.id))
        options = {track.id: track for track in (*picks, *nearby, *toward, *departure)}

        def extend():
            for tracks, fits, total, worst, repeats in paths:
                used = {member.id for member in tracks}
                credited = credits[target.id].union(*(credits[identifier] for identifier in used))
                for track in options.values():
                    if track.id not in used:
                        fit = edge(tracks[-1], track)
                        next_repeats = repeats + bool(credited & credits[track.id])
                        yield ((*tracks, track), (*fits, fit), total + fit.loss, max(worst, fit.loss), next_repeats)

        def route_cost(path):
            tracks, _, total, worst, repeats = path
            remaining = steps - step
            leg_loss = estimated_leg_loss(tracks[-1], remaining)
            return (total + remaining * leg_loss + WEAKEST_LEG_WEIGHT * max(worst, leg_loss)
                    + ARTIST_REPEAT_COST * repeats)

        paths = nsmallest(24, extend(), key=route_cost)
        if not paths:
            return []

    return [Route((*tracks, target), (*fits, edge(tracks[-1], target)), repeats)
            for tracks, fits, _, _, repeats in paths[:limit]]
