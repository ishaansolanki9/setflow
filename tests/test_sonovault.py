import io
import json
import unittest
from unittest.mock import patch

from app.sonovault import CACHE_TTL, Recording, Sonovault, mix_ready_tracks, mixing_tracks


def response(*rows):
    return io.BytesIO(json.dumps({"results": rows}).encode())


def match(title, artist, duration, bpm, key):
    return {"status": "matched", "track": {"title": title, "artists": [{"name": artist}], "duration": duration,
                                           "bpm": bpm, "key_alphanumeric": key}}


class SonovaultTest(unittest.TestCase):
    def test_verification_distinguishes_unmatched_from_unchecked(self):
        client = Sonovault("unit-test-key")
        queries = [Recording(f"Track {i}", "Artist", 100, str(i)) for i in (1, 2, 3)]
        reply = response(match("Track 1", "Artist", 100, 129, "8A"), {"status": "not_found"},
                         {"status": "skipped_no_credits"})
        with patch("app.sonovault.urlopen", return_value=reply):
            result = client.verify(queries, fetch=True)
        self.assertEqual(set(result.values), {queries[0]})
        self.assertEqual(result.checked, frozenset(queries[:2]))
        self.assertIn("monthly lookup credits", result.issue)

    def test_batches_musicbrainz_ids_and_preserves_library_measurements(self):
        client = Sonovault("unit-test-key")
        mbid = "60fa767a-d85d-4991-82bc-4294e0b11ae7"
        rows = [{"track_id": 1, "title": "One More Time", "artist_name": "Daft Punk", "duration_seconds": 321,
                 "catalog_kind": "musicbrainz", "external_id": mbid, "tempo_bpm": 123.5},
                {"track_id": 2, "title": "Already measured", "artist_name": "Artist", "tempo_bpm": 140,
                 "musical_key": "8A", "genres": ["Dubstep"]}]
        online = match("One More Time", "Daft Punk", 320, 122, "10B")
        online["track"].update(genre=["Electronic"], subgenre=["French House"])
        with patch("app.sonovault.urlopen", return_value=response(online)) as send:
            tracks, issue = mixing_tracks(rows, client, fetch=True)
            self.assertEqual(mixing_tracks(rows, client, fetch=True), (tracks, None))
        request = send.call_args.args[0]
        self.assertEqual(json.loads(request.data), {"input_type": "musicbrainz_id", "items": [mbid]})
        self.assertEqual(request.get_header("X-api-key"), "unit-test-key")
        send.assert_called_once()
        self.assertIsNone(issue)
        self.assertEqual((tracks[1].bpm, tracks[1].key, tracks[1].sonovault_fields), (123.5, "10B", ("key", "genre")))
        self.assertEqual(tracks[1].genres, ("French House", "Electronic"))
        self.assertEqual((tracks[2].bpm, tracks[2].key, tracks[2].sonovault_fields), (140, "8A", ()))

    def test_name_fallback_checks_edit_and_duration(self):
        client = Sonovault("unit-test-key")
        rows = [
            {"track_id": 1, "title": "Don't Laugh (Extended Mix)", "artist_name": "Josh Wink", "duration_seconds": 360,
             "catalog_kind": "musicbrainz", "external_id": "987f08d6-e01c-411f-b238-165568fee77a"},
            {"track_id": 2, "title": "Second Track", "artist_name": "Artist", "duration_seconds": 300},
            {"track_id": 3, "title": "Third Track (Extended Mix)", "artist_name": "Artist", "duration_seconds": 300},
        ]
        replies = [response({"status": "not_found"}),
                   response(match("Don’t Laugh - Extended Mix", "Josh Wink", 359, 132, "8A"),
                            match("Second Track", "Artist", 148, 130, "8B"),
                            match("Third Track (Radio Edit)", "Artist", 300, 129, "6A"))]
        with patch("app.sonovault.urlopen", side_effect=replies) as send:
            tracks, issue = mixing_tracks(rows, client, fetch=True)
        self.assertEqual([json.loads(call.args[0].data)["input_type"] for call in send.call_args_list],
                         ["musicbrainz_id", "track_name"])
        self.assertIsNone(issue)
        self.assertEqual((tracks[1].bpm, tracks[1].key), (132, "8A"))
        self.assertIsNone(tracks[2].bpm)
        self.assertIsNone(tracks[3].key)

    def test_name_fallback_cannot_qualify_a_saved_online_bridge(self):
        client = Sonovault("unit-test-key")
        mbid = "60fa767a-d85d-4991-82bc-4294e0b11ae7"
        row = {"track_id": 1, "title": "One More Time", "artist_name": "Daft Punk", "duration_seconds": 321,
               "catalog_kind": "musicbrainz", "external_id": mbid}
        online = match("One More Time", "Daft Punk", 321, 123, None)
        online["track"]["genre"] = ["House"]
        replies = [response({"status": "not_found"}), response(online)]
        with patch("app.sonovault.urlopen", side_effect=replies) as send:
            tracks, issue = mixing_tracks([row], client, fetch=True)
            self.assertEqual((tracks[1].bpm, issue), (123, None))
            self.assertEqual(mix_ready_tracks([row], client, fetch=True), ({}, None))
        self.assertEqual(send.call_count, 2)

    def test_verified_online_track_reuses_search_measurements_as_a_bridge(self):
        client = Sonovault("unit-test-key")
        mbid = "60fa767a-d85d-4991-82bc-4294e0b11ae7"
        row = {"track_id": 1, "title": "One More Time", "artist_name": "Daft Punk", "duration_seconds": 321,
               "catalog_kind": "musicbrainz", "external_id": mbid}
        online = match("One More Time", "Daft Punk", 321, 123, None)
        online["track"]["genre"] = ["House"]
        with patch("app.sonovault.urlopen", return_value=response(online)) as send:
            client.measurements([Recording.from_row(row)], fetch=True, exact_only=True)
            tracks, issue = mix_ready_tracks([row], client, fetch=True)
        self.assertEqual((tracks[1].bpm, tracks[1].intensity, issue), (123, 4, None))
        send.assert_called_once()

    def test_partial_quota_response_retains_only_measured_rows_and_expires(self):
        client = Sonovault("unit-test-key")
        rows = [{"track_id": i, "title": f"Track {i}", "artist_name": "Artist"} for i in (1, 2)]
        reply = response(match("Track 1", "Artist", 100, 129, "8A"), {"status": "skipped_no_credits"})
        with patch("app.sonovault.monotonic", return_value=100) as clock, patch("app.sonovault.urlopen", return_value=reply) as send:
            tracks, issue = mixing_tracks(rows, client, fetch=True)
            self.assertIn("monthly lookup credits", issue)
            self.assertEqual((tracks[1].bpm, tracks[2].bpm), (129, None))
            self.assertEqual(mixing_tracks(rows, client, fetch=True), (tracks, issue))
            send.assert_called_once()
            clock.return_value += CACHE_TTL
            expired, _ = mixing_tracks(rows, client)
        self.assertIsNone(expired[1].bpm)


if __name__ == "__main__":
    unittest.main()
