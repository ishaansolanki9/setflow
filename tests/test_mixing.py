import unittest

from app.mixing import MixTrack, camelot, find_routes, rank_tracks, transition_fit


class MixingTest(unittest.TestCase):
    def test_tempo_and_key_can_outweigh_genre(self):
        start = MixTrack(1, "Start", "Rapper", 128, "A minor", ("Rap",))
        slower = MixTrack(2, "Slower", "Rapper", 100, "A minor", ("Rap",))
        house = MixTrack(3, "Club mix", "Producer", 128, "C major", ("House",))
        result = rank_tracks(start, [slower, house], 2)
        self.assertEqual(result[0][0], house)
        self.assertEqual(result[0][1].key_label, "Relative keys")

    def test_half_time_and_key_spellings(self):
        source, target = MixTrack(1, "A", "A", 87, "D♭ minor"), MixTrack(2, "B", "B", 174, "12A")
        fit = transition_fit(source, target)
        self.assertEqual(fit.tempo_gap, 0)
        self.assertIn("double-time", fit.tempo_label)
        self.assertEqual(fit.key_label, "Same key")
        self.assertEqual(camelot("C# min"), camelot("D♭ minor"))

    def test_missing_tempo_and_key_are_explained(self):
        known, unknown = MixTrack(1, "A", "A", 125, "8A"), MixTrack(2, "B", "B")
        fit = transition_fit(known, unknown)
        self.assertIsNone(fit.tempo_gap)
        self.assertIn("BPM unavailable", fit.reason)
        self.assertIn("Key unavailable", fit.reason)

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
