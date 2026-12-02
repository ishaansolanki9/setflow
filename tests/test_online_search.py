import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from streamlit.testing.v1 import AppTest

from app import musicbrainz as mb
from app.online_search import checked_recordings
from app.sonovault import Measurements, Recording, Verification


class OnlineSearchTest(unittest.TestCase):
    def test_route_starts_blank_and_uses_unsaved_live_recordings(self):
        def recording(index, title):
            return {"id": str(index), "title": title, "artist": "Artist", "duration": 210}

        tempos = {"1": 150, "2": 125, "3": 141, "4": 133}

        def verify(_, recordings, *, fetch):
            return Verification({row: Measurements(bpm=tempos[row.musicbrainz_id], genres=("House",))
                                 for row in recordings}, frozenset(recordings), None)

        source = """
from app.sonovault import Sonovault
from app.studio import route_planner
route_planner(None, (999,), Sonovault('unit-test-key'))
"""
        bridges = [recording(3, "First live bridge"), recording(4, "Second live bridge")]
        with patch("app.online_search.store.recordings_by_mbid", return_value={}), \
                patch("app.studio.store.saved_recordings", return_value=[]), \
                patch("app.sonovault.Sonovault.verify", new=verify), \
                patch("app.studio.discover_page", return_value=(bridges, {}, None)) as discover:
            app = AppTest.from_string(source).run()
            self.assertTrue(next(button for button in app.button if button.label == "Build route").disabled)
            self.assertEqual({field.label for field in app.text_input if field.label.startswith("Find ")},
                             {"Find starting track", "Find destination track"})
            app.session_state["studio_route_from_choice"] = recording(1, "Start")
            app.session_state["studio_route_to_choice"] = recording(2, "Destination")
            app.run()
            next(button for button in app.button if button.label == "Build route").click().run()

        self.assertFalse(app.exception)
        discover.assert_called_once()
        itinerary = next(element.proto.body for element in app.get("html") if 'class="sf-route"' in element.proto.body)
        self.assertIn("First live bridge", itinerary)
        self.assertIn("Second live bridge", itinerary)

    def test_artist_search_keeps_earlier_results_when_checking_more(self):
        artist = {"id": "056e4f3e-d505-4dad-8ec1-d04f521cbb56", "name": "Artist"}

        def tracks(start, stop):
            return [{"id": str(index), "title": f"Track {index:02}", "artist": "Artist", "duration": 210,
                     "year": "2026", "version": None, "release": None,
                     "url": f"https://musicbrainz.org/recording/{index}"} for index in range(start, stop)]

        sampled = set()

        def verify(_, recordings, *, fetch):
            if fetch:
                sampled.update(recordings)
            checked = frozenset(recordings) & sampled
            return Verification({recording: Measurements(bpm=126, genres=("House",)) for recording in checked}, checked, None)

        source = """
import streamlit as st
from app.online_search import musicbrainz_results
from app.sonovault import Sonovault
st.session_state.setdefault('test_search_mode', 'Artist')
musicbrainz_results('Artist', 'test_search', Sonovault('unit-test-key'))
"""
        batches = [(tracks(1, 101), 100, 106), (tracks(100, 106), 6, 106)]
        with patch("app.online_search._artists", return_value=[artist]), \
                patch("app.online_search._artist_page", side_effect=batches) as page, \
                patch("app.online_search.store.recordings_by_mbid", return_value={}), \
                patch("app.sonovault.Sonovault.verify", new=verify):
            app = AppTest.from_string(source).run()
            self.assertFalse(app.exception)
            self.assertEqual(len(app.dataframe[0].value), 100)
            self.assertEqual(app.button[0].label, "Check all remaining matches")
            app.button[0].click().run()

        self.assertFalse(app.exception)
        self.assertEqual(len(app.dataframe[0].value), 105)
        self.assertIn("Track 01", app.dataframe[0].value["Track"].tolist())
        self.assertIn("Track 105", app.dataframe[0].value["Track"].tolist())
        self.assertEqual([call.args[2] for call in page.call_args_list], [0, 100])

    def test_only_complete_distinct_recordings_are_shown(self):
        class Client:
            def verify(self, queries, *, fetch):
                self.calls = list(queries), fetch
                return Verification(values, frozenset(queries), None)

        rows = [{"id": str(index), "title": f"Track {index}", "artist": "Artist"} for index in range(6)]
        recordings = [Recording.from_musicbrainz(row) for row in rows]
        values = dict(zip(recordings, (
            Measurements(bpm=126, genres=("House",), catalog_id=22),
            Measurements(genres=("House",)),
            Measurements(bpm=126),
            Measurements(bpm=126, genres=("Electronic",)),
            Measurements(bpm=126, genres=("Electronic",)),
            Measurements(bpm=126, genres=("House",), catalog_id=22),
        ), strict=True))
        client = Client()
        excerpt = {"id": "6", "title": "Track 6", "artist": "Artist", "version": "part of ‘Dance Collection’ DJ‐mix"}
        override = {"4": {"track_id": 4, "title": "Track 4", "artist_name": "Artist", "intensity_rating": 2}}
        ready, checked, total, issue = checked_recordings([*rows, rows[0], excerpt], client, overrides=override)
        self.assertEqual(client.calls, (recordings, True))
        self.assertEqual((checked, total, issue), (6, 6, None))
        self.assertEqual([(match.track.id, match.track.intensity) for match in ready], [("0", 4), ("4", 2)])

    def test_recording_and_artist_share_one_query(self):
        records = [
            {"id": "d3adcbf7-829a-4d44-bb26-3ea4afae9948", "title": "Around the World (Daft Punk Tribute)",
             "artist-credit": [{"name": "Tribute Act"}]},
            {"id": "93cead73-5634-4b31-9c63-a9e3d5dba70d", "title": "Around the World",
             "artist-credit": [{"name": "Daft Punk"}], "first-release-date": "1997"},
        ]
        with patch("app.musicbrainz._fetch", return_value={"recordings": records}) as fetch:
            matches, _, _ = mb.search_recordings("Around the World Daft Punk")
        query = parse_qs(urlsplit(fetch.call_args.args[0].full_url).query)["query"][0]
        self.assertIn('recording:"Around the World" AND artistname:"Daft Punk"', query)
        self.assertEqual(matches[0]["artist"], "Daft Punk")

    def test_artist_search_and_recording_pages_use_the_artist_entity(self):
        artist_id = "056e4f3e-d505-4dad-8ec1-d04f521cbb56"
        recording_id = "60fa767a-d85d-4991-82bc-4294e0b11ae7"
        responses = [{"artists": [{"name": "Daft Punk Tribute"}, {"id": artist_id, "name": "Daft Punk"}]},
                     {"count": 104, "recordings": [{"id": recording_id, "title": "One More Time"}]}]
        with patch("app.musicbrainz._fetch", side_effect=responses) as fetch:
            artist = mb.search_artists("Daft Punk")[0]
            tracks, returned, total = mb.artist_recordings_page(artist["id"], artist["name"], 100)
        artist_url, tracks_url = [urlsplit(call.args[0].full_url) for call in fetch.call_args_list]
        self.assertEqual(artist_url.path, "/ws/2/artist")
        self.assertEqual(tracks_url.path, "/ws/2/recording")
        params = parse_qs(tracks_url.query)
        self.assertTrue(params["query"][0].startswith(f"arid:{artist_id} OR "))
        self.assertIn("status:official", params["query"][0])
        self.assertEqual((params["limit"], params["offset"]), (["100"], ["100"]))
        self.assertEqual((tracks[0]["title"], tracks[0]["artist"], returned, total), ("One More Time", "Daft Punk", 1, 104))

    def test_artist_track_title_is_scoped_to_the_selected_artist(self):
        artist_id = "056e4f3e-d505-4dad-8ec1-d04f521cbb56"
        with patch("app.musicbrainz._fetch", return_value={}) as fetch:
            mb.artist_recordings_page(artist_id, "Daft Punk", 0, title="One More Time", limit=20)
        params = parse_qs(urlsplit(fetch.call_args.args[0].full_url).query)
        self.assertEqual(params["query"], [f'arid:{artist_id} AND recording:"One More Time"'])

    def test_track_and_album_search_can_apply_a_separate_artist_filter(self):
        with patch("app.musicbrainz._fetch", return_value={}) as fetch:
            mb.search_recordings("One More Time", "Daft Punk", album="Discovery")
            mb.search_albums("Discovery", "Daft Punk")
        tracks_url, albums_url = [urlsplit(call.args[0].full_url) for call in fetch.call_args_list]
        self.assertEqual(parse_qs(tracks_url.query)["query"],
                         ['recording:"One More Time" AND artistname:"Daft Punk" AND release:"Discovery"'])
        self.assertEqual(albums_url.path, "/ws/2/release-group")
        self.assertIn(' AND artistname:"Daft Punk"', parse_qs(albums_url.query)["query"][0])

    def test_edition_preserves_disc_order_and_returns_recording_ids(self):
        release_id = "098060d4-ba3c-469d-88b0-08642261c7ab"
        recording_id = "60fa767a-d85d-4991-82bc-4294e0b11ae7"
        track = {"id": "a-track-id", "number": "1", "title": "One More Time", "length": 320840,
                 "recording": {"id": recording_id, "title": "One More Time", "artist-credit": [{"name": "Daft Punk"}]}}
        release = {"title": "Discovery", "date": "2001-03-12",
                   "media": [{"position": 1, "tracks": [track]}, {"position": 2, "tracks": [track]}]}
        with patch("app.musicbrainz._fetch", return_value=release) as fetch:
            rows = mb.edition_tracks(release_id)
        url = urlsplit(fetch.call_args.args[0].full_url)
        self.assertEqual((url.path, parse_qs(url.query)["inc"]), (f"/ws/2/release/{release_id}", ["recordings+artist-credits"]))
        self.assertEqual([row["position"] for row in rows], ["1.1", "2.1"])
        self.assertEqual((rows[0]["id"], rows[0]["artist"], rows[0]["duration"], rows[0]["release"]),
                         (recording_id, "Daft Punk", 321, "Discovery"))


if __name__ == "__main__":
    unittest.main()
