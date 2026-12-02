from dataclasses import replace
import unittest

from app import musicbrainz
from app.mixing import MixTrack, camelot, discovery_genres, find_routes, rank_tracks, transition_fit


class MixingTest(unittest.TestCase):
    def test_broad_tag_and_estimated_intensity_do_not_make_a_perfect_match(self):
        rap = MixTrack(1, "Rap track", "Artist A", 105, genres=("Hip-Hop/Rap",))
        tagged_pop = MixTrack(2, "Pop track", "Artist B", 105, genres=("Pop", "Hip-Hop/Rap"))
        specific = MixTrack(3, "Rap crossover", "Artist C", 105, genres=("Pop Rap",))
        fit = transition_fit(rap, tagged_pop)
        self.assertEqual(fit.genre_label, "Broad genre overlap")
        self.assertIn("Intensity uncertain", fit.intensity_label)
        self.assertLess(fit.score, transition_fit(rap, specific).score)
        self.assertLess(fit.score, 80)

    def test_vocal_only_candidates_are_skipped_in_automatic_mixes(self):
        start = MixTrack(1, "Start", "Artist A", 100, genres=("Pop",))
        target = MixTrack(2, "End", "Artist B", 104, genres=("Pop",))
        vocal = MixTrack(3, "A song (a cappella)", "Artist C", 102, genres=("Pop",))
        stem = replace(vocal, id=4, title="Another song", version="isolated vocals")
        actual_mix = replace(vocal, id=5, title="Another song (Vocal Mix)", artist="Artist D")
        candidates = [vocal, stem, actual_mix]
        self.assertEqual([track for track, _ in rank_tracks(start, candidates, 3)], [actual_mix])
        self.assertEqual(find_routes(start, target, candidates, 2)[0].tracks[1], actual_mix)
        self.assertEqual(find_routes(start, vocal, [], 1)[0].tracks[-1], vocal)

    def test_route_prefers_new_artists_when_musical_fit_is_similar(self):
        start = MixTrack(1, "Start", "Artist A", 100, genres=("Hip-Hop/Rap",), artist_ids=("artist-a",))
        target = MixTrack(2, "End", "Artist B", 108, genres=("Hip-Hop/Rap",))
        collaborator = MixTrack(3, "Crossover", "Artist C featuring a name variation", 104,
                                genres=("Hip-Hop/Rap",), artist_ids=("artist-c", "artist-a"))
        fresh = MixTrack(4, "Independent bridge", "Artist D", 104.5, genres=("Hip-Hop/Rap",))
        alternates = find_routes(start, target, [collaborator, fresh], 2)
        self.assertEqual(alternates[0].tracks[1], fresh)
        self.assertEqual(alternates[0].artist_repeats, 0)
        self.assertEqual(alternates[1].artist_repeats, 1)
        self.assertEqual(find_routes(start, target, [collaborator], 2)[0].tracks[1], collaborator)

    def test_cross_genre_discovery_searches_crossover_styles_without_artist_filters(self):
        rap = MixTrack(1, "Start", "Artist A", 97.5, genres=("Hip-Hop/Rap",))
        pop = MixTrack(2, "End", "Artist B", 108, genres=("Pop",))
        queries = musicbrainz.discovery_queries(discovery_genres((rap, pop)))
        self.assertEqual(len(queries), 3)
        self.assertIn('tag:"hip hop"', queries[0])
        self.assertIn('tag:"pop rap"', queries[1])
        self.assertIn('tag:"pop"', queries[2])
        self.assertTrue(all("artistname:" not in query and "arid:" not in query for query in queries))

    def test_cross_genre_matches_can_rank_well(self):
        start = MixTrack(1, "Start", "Rapper", 128, "A minor", ("Rap",))
        slower = MixTrack(2, "Slower", "Rapper", 100, "A minor", ("Rap",))
        house = MixTrack(3, "Club mix", "Producer", 128, "C major", ("House",))
        result = rank_tracks(start, [slower, house], 2)
        self.assertEqual(result[0][0], house)
        self.assertEqual(result[0][1].genre_label, "Genre crossover")

    def test_half_time_and_key_spellings(self):
        source, target = MixTrack(1, "A", "A", 87, "D♭ minor"), MixTrack(2, "B", "B", 174, "12A")
        fit = transition_fit(source, target)
        self.assertEqual(fit.tempo_gap, 0)
        self.assertIn("double-time", fit.tempo_label)
        self.assertEqual(camelot("C# min"), camelot("D♭ minor"))

    def test_missing_scoring_metadata_is_explained(self):
        known, unknown = MixTrack(1, "A", "A", 125, "8A"), MixTrack(2, "B", "B")
        fit = transition_fit(known, unknown)
        self.assertIsNone(fit.tempo_gap)
        self.assertEqual(fit.reason, "BPM unavailable · Genre unavailable · Intensity uncertain")

    def test_musical_keys_do_not_change_scores_or_route_order(self):
        start = MixTrack(1, "Start", "Producer", 128, "8A", ("House",))
        target = replace(start, id=2, title="Destination")
        candidates = [replace(start, id=3, title="First bridge"), replace(start, id=4, title="Second bridge", bpm=130)]
        changed = [replace(candidates[0], key="4B"), replace(candidates[1], key=None)]
        self.assertEqual(transition_fit(start, candidates[0]), transition_fit(start, changed[0]))
        original = find_routes(start, target, candidates, 2)
        reranked = find_routes(replace(start, key="2B"), replace(target, key="6A"), changed, 2)
        self.assertEqual([(route.tracks[1].id, route.fits) for route in original],
                         [(route.tracks[1].id, route.fits) for route in reranked])

    def test_route_prefers_a_dance_bridge_over_a_closer_rock_track(self):
        start = MixTrack(1, "Start", "Producer", 150, "2A", ("Dubstep",))
        target = MixTrack(2, "End", "Producer", 126, "5A", ("Dance Pop", "Dance"))
        rock = MixTrack(3, "Rock show", "Band", 137.5, genres=("Rock",), kind="archive")
        dance = MixTrack(4, "Club mix", "Producer", 134, "4A", ("Techno",))
        route = find_routes(start, target, [rock, dance], 2)[0]
        self.assertEqual(route.tracks, (start, dance, target))
        self.assertEqual(route.fits[0].genre_label, "Genre crossover")
        self.assertEqual(transition_fit(start, rock).genre_label, "Different genres")

    def test_mix_fit_weights_tempo_genre_and_intensity(self):
        row = {"track_id": 1, "title": "Start", "artist_name": "Producer", "tempo_bpm": 128,
               "genres": ["House"], "catalog_kind": "archive", "energy": 0.1}
        start = MixTrack.from_row(row)
        similar = MixTrack.from_row({**row, "track_id": 2, "title": "Match", "energy": 0.95})
        self.assertEqual(transition_fit(start, similar).score, 100)
        self.assertEqual(transition_fit(start, replace(similar, genres=("Rock",), intensity_rating=4)).score, 70)
        self.assertEqual(transition_fit(start, replace(similar, bpm=180)).score, 60)
        self.assertEqual(transition_fit(start, replace(similar, intensity_rating=1)).score, 70)

    def test_driving_route_avoids_trippy_bridges_with_matching_genre(self):
        start = MixTrack(1, "Blah Blah", "Crankdat & RUVLO", 150, genres=("Dubstep",))
        target = MixTrack(2, "Titanium", "David Guetta", 126, genres=("Dance",))
        trip_hop = MixTrack(3, "She Wore a Violet Scarf", "Marrach with H. Stewart", 139.719,
                            genres=("Dubstep", "Trip-Hop", "Electronic"))
        idm = MixTrack(4, "Take Me Elsewhere", "Candlestickmaker", 130.011,
                       genres=("Dance", "Dubstep", "Electronic", "House", "IDM", "Techno"))
        first_bridge = MixTrack(5, "Driving bass", "Producer", 137, genres=("Dubstep",))
        second_bridge = MixTrack(6, "Club remix", "Producer", 132, genres=("Dubstep", "EDM"))
        self.assertEqual((start.intensity, trip_hop.intensity, idm.intensity, target.intensity), (4, 2, 3, 4))
        self.assertEqual(transition_fit(start, trip_hop).intensity_label, "Intensity drops 4 → 2")
        routes = find_routes(start, target, [trip_hop, idm, first_bridge, second_bridge], 3)
        self.assertEqual(routes[0].tracks, (start, first_bridge, second_bridge, target))

    def test_saved_rating_takes_priority_over_the_style_estimate(self):
        start = MixTrack(1, "Start", "Producer", 128, genres=("House",), intensity_rating=5)
        target = replace(start, id=2, title="Destination")
        quieter = replace(start, id=3, title="Quieter mix", intensity_rating=2)
        peak = replace(start, id=4, title="Peak mix", bpm=131)
        self.assertEqual(find_routes(start, target, [quieter, peak], 2)[0].tracks[1], peak)
        self.assertEqual(replace(quieter, intensity_rating=None).intensity, 4)

    def test_related_genre_can_beat_an_exact_tempo(self):
        start = MixTrack(1, "Start", "Producer", 128, genres=("House",))
        target = replace(start, id=2, title="Destination", genres=("Tech House",))
        exact_tempo = replace(start, id=3, title="Rock track", genres=("Rock",))
        similar_style = replace(start, id=4, title="Deep house track", bpm=136, genres=("Deep House",))
        route = find_routes(start, target, [exact_tempo, similar_style], 2)[0]
        self.assertEqual(route.tracks, (start, similar_style, target))
        self.assertEqual(route.fits[0].genre_label, "Related genres")

    def test_routes_use_exact_steps_without_repeating_tracks(self):
        tracks = [MixTrack(i, str(i), "Artist", 122 + i, "8A") for i in range(15)]
        for steps in (1, 2, 3, 12):
            routes = find_routes(tracks[0], tracks[-1], tracks, steps)
            self.assertTrue(routes)
            for route in routes:
                self.assertEqual((route.tracks[0], route.tracks[-1]), (tracks[0], tracks[-1]))
                self.assertEqual(len(route.fits), steps)
                self.assertEqual(len({track.id for track in route.tracks}), steps + 1)
        self.assertEqual(find_routes(tracks[0], tracks[-1], tracks[:2], 3), [])

    def test_route_spreads_tempo_change_across_bridges(self):
        start = MixTrack(1, "Start", "Artist", 128, "8A")
        target = MixTrack(2, "End", "Artist", 174, "8A")
        first = MixTrack(3, "First bridge", "Artist", 142, "8A")
        second = MixTrack(4, "Second bridge", "Artist", 157, "8A")
        decoys = [MixTrack(i, str(i), "Artist", 128, "8A") for i in range(5, 35)]
        unknown = MixTrack(35, "Missing BPM", "Artist", key="8A")
        route = find_routes(start, target, [first, second, unknown, *decoys], 3)[0]
        self.assertEqual(route.tracks, (start, first, second, target))
        self.assertLess(max(fit.tempo_gap for fit in route.fits), 11)


if __name__ == "__main__":
    unittest.main()
