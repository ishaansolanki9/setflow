import csv
from dataclasses import replace
from io import StringIO
import json
import unittest

from scripts.load_dj_catalog import CSV_FIELDS, DEFAULT_CATALOG, GENRES, mix_vector, read_recordings


class CatalogTest(unittest.TestCase):
    def test_seed_covers_every_genre_and_has_stable_ids(self):
        recordings = read_recordings(DEFAULT_CATALOG.read_text(encoding="utf-8"))
        self.assertEqual({track.genres[0] for track in recordings}, set(GENRES))
        self.assertEqual([track.catalog_id for track in recordings], sorted({track.catalog_id for track in recordings}))
        self.assertTrue(all(track.tempo_url for track in recordings if track.listed_bpm is not None))

    def test_tempo_scaling_respects_genre_and_retains_the_listed_value(self):
        bass = next(track for track in read_recordings(DEFAULT_CATALOG.read_text(encoding="utf-8"))
                    if track.title == "Baddadan (Extended Mix)")
        self.assertEqual((bass.listed_bpm, bass.mix_bpm), (87, 174))
        self.assertEqual(replace(bass, genres=("Rap",)).mix_bpm, 87)
        self.assertEqual(json.loads(mix_vector(replace(bass, listed_bpm=None)))[6], 0)

    def test_non_beatport_tempo_requires_a_source(self):
        recording = [1, "Track", "Artist", "Pop", 205, 108, "", "https://soundcloud.com/artist/track", "", ""]
        stream = StringIO()
        writer = csv.writer(stream)
        writer.writerow(CSV_FIELDS)
        writer.writerow(recording)
        with self.assertRaisesRegex(ValueError, "Supply a tempo source"):
            read_recordings(stream.getvalue())


if __name__ == "__main__":
    unittest.main()
