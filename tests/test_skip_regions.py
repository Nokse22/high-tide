# Skipping songs by release region: mixes, radio and autoplay leave out songs whose
# ISRC was registered in a picked country, of a picked genre, or written in another
# alphabet. A song or album started by the user always plays, and a song without an
# ISRC or genres is never skipped for them.

import copy
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import support
import tidalapi
from gi.repository import GLib, GObject
from tidalapi.album import Album
from tidalapi.mix import Mix
from tidalapi.playlist import Playlist

from high_tide.lib import ai, player_object, regions, tidal_compat
from high_tide.lib.player_object import PlayerObject, RepeatType

tidal_compat.install()
ANSWER = support.sample("track")


def song(id, isrc=None, title="Song", artist="Someone", album="Album"):
    answer = copy.deepcopy(ANSWER)
    who = dict(answer["artist"], name=artist)
    answer.update(id=id, isrc=isrc, title=title, version=None, artist=who)
    answer.update(artists=[who], album=dict(answer["album"], title=album))
    return tidalapi.Session().parse_track(answer)


def mix_of(*tracks):
    mix = Mix(Mock(), None)
    mix.id, mix._items, mix._retrieved = "themix", list(tracks), True
    return mix


AUSTRIAN, GERMAN, AMERICAN = "ATN261454503", "DEQR41700673", "QMDA72644884"


class RegionsTest(unittest.TestCase):
    def setUp(self):
        regions._isrcs.clear()
        regions._genres.clear()
        self.addCleanup(regions.set_skipped, [], False)
        regions.set_skipped(["AT"], False)


class PrefixTest(RegionsTest):
    def test_a_picked_country_is_skipped(self):
        self.assertTrue(regions.is_skipped(song(1, AUSTRIAN)))
        self.assertTrue(regions.is_skipped(song(1, "at-n26-14-54503")))
        self.assertFalse(regions.is_skipped(song(1, GERMAN)))

    def test_nothing_picked_skips_nothing(self):
        regions.set_skipped([], False)
        self.assertFalse(regions.is_on())
        for isrc in (AUSTRIAN, GERMAN, None):
            self.assertFalse(regions.is_skipped(song(1, isrc, "Кино")))

    def test_all_the_codes_of_a_country_count(self):
        regions.set_skipped(["US", "GB"], False)
        for code in ("US", "QM", "QT", "QZ", "GB", "UK", "GX"):
            self.assertTrue(regions.is_skipped(song(1, code + "DA72644884")), code)
        self.assertFalse(regions.is_skipped(song(1, AUSTRIAN)))

    def test_a_song_without_a_usable_isrc_is_never_skipped(self):
        regions.set_skipped(regions.COUNTRIES, False)
        for isrc in (None, "", "AT", "nonsense", "ATN26145450"):
            self.assertFalse(regions.is_skipped(song(1, isrc)), isrc)

    def test_codes_of_no_country_are_never_skipped(self):
        regions.set_skipped(regions.COUNTRIES, False)
        for code in ("TC", "DG", "CP", "ZZ", "UP"):
            self.assertFalse(regions.is_skipped(song(1, code + "AB12345678")), code)

    def test_everyday_names(self):
        self.assertLessEqual(set(regions.EVERYDAY_NAMES), set(regions.COUNTRIES))
        with patch.dict("os.environ", LANGUAGE="C"):
            names = regions.names()
        self.assertEqual(names["RU"], "Russia")
        # Two countries: they need different names
        self.assertEqual((names["CG"], names["CD"]), ("Congo", "DR Congo"))
        self.assertEqual(len(set(names.values())), len(names))
        formal = [n for n in names.values() if "," in n or "(" in n]
        self.assertEqual(formal, [])

    def test_a_translated_formal_name_beats_an_english_one(self):
        german = Mock(gettext=lambda n: {"Russian Federation": "Russland!"}.get(n, n))
        with patch.object(regions, "translation", return_value=german):
            with patch.object(regions, "_", side_effect=lambda n: n):
                self.assertEqual(regions.names()["RU"], "Russland!")
                self.assertEqual(regions.names()["CD"], "DR Congo")

    def test_every_country_has_a_name(self):
        self.assertEqual(regions.names().keys(), regions.COUNTRIES.keys())
        self.assertTrue(all(len(name) > 2 for name in regions.names().values()))
        self.assertLessEqual(set(regions.OTHER_CODES.values()), set(regions.COUNTRIES))
        self.assertEqual(regions.codes_of("US"), ["US", "QM", "QT", "QZ"])


class AlphabetTest(RegionsTest):
    def test_other_alphabets(self):
        for text in (
            "夜に駆ける",
            "夜",
            "봄날",
            "Кино",
            "مرحبا",
            "Ελλάδα",
            "हिन्दी",
            "Loveソング",
            "Song (Русская версия)",
        ):
            self.assertTrue(regions.in_other_alphabet(text), text)

    def test_latin_names_and_decoration(self):
        for text in (
            "ROSALÍA",
            "Agüita",
            "Straße Ø",
            "Bzrp Music Sessions, Vol. 0/66",
            "KoЯn",
            "Ω",
            "Δ V",
            "Ⅱ №1 ª",
            "ＷＩＤＥ",
            "Hawaiʻi",
            "!!!",
            "",
            None,
        ):
            self.assertFalse(regions.in_other_alphabet(text), text)

    def test_title_artist_and_album_are_checked(self):
        regions.set_skipped([], True)
        self.assertTrue(regions.is_skipped(song(1, title="봄날")))
        self.assertTrue(regions.is_skipped(song(1, artist="Кино")))
        self.assertTrue(regions.is_skipped(song(1, album="無限大")))
        self.assertFalse(regions.is_skipped(song(1, AUSTRIAN)))

    def test_off_unless_turned_on(self):
        self.assertFalse(regions.is_skipped(song(1, GERMAN, "봄날")))


class MissingIsrcsTest(RegionsTest):
    """TIDAL's page of a mix leaves the ISRCs out"""

    def session(self, pages):
        answers = [Mock(json=Mock(return_value=page)) for page in pages]
        return SimpleNamespace(request=Mock(request=Mock(side_effect=answers)))

    def entry(self, id, isrc):
        return {"type": "track", "item": {"id": id, "isrc": isrc}}

    def test_asked_for_page_by_page_and_only_once(self):
        session = self.session([
            {"totalNumberOfItems": 2, "items": [self.entry(1, AUSTRIAN)]},
            {"totalNumberOfItems": 2, "items": [self.entry(2, GERMAN)]},
        ])
        tracks = [song(1), song(2), song(3)]
        regions.fill_details(session, "themix", tracks)
        self.assertEqual([t.isrc for t in tracks], [AUSTRIAN, GERMAN, None])
        # Song 3 has none: not asked for again
        again = [song(1), song(3)]
        regions.fill_details(session, "themix", again)
        self.assertTrue(regions.is_skipped(again[0]))
        self.assertEqual(session.request.request.call_count, 2)

    def test_not_asked_for_without_regions(self):
        regions.set_skipped([], True)
        session = self.session([])
        regions.fill_details(session, "themix", [song(1)])
        session.request.request.assert_not_called()

    def test_no_answer_skips_nothing_and_is_asked_again(self):
        session = self.session([])
        session.request.request.side_effect = OSError
        tracks = [song(1)]
        with self.assertLogs(regions.logger, "ERROR"):
            regions.fill_details(session, "themix", tracks)
        self.assertFalse(regions.is_skipped(tracks[0]))
        self.assertTrue(regions.missing_details(tracks))


class OwnSongsTest(RegionsTest):
    """The numbers in Preferences: what picking a country would take away"""

    def count(self, lists, saved=(), playlists=()):
        def request(method, path, params):
            answer = lists[path]
            if isinstance(answer, Exception):
                raise answer
            entries = [{"item": {"id": n, "isrc": i}} for n, i in enumerate(answer)]
            page = {"items": entries, "totalNumberOfItems": len(entries)}
            return Mock(json=lambda: page)

        def row(path, *items):
            return SimpleNamespace(_more=SimpleNamespace(api_path=path), items=items)

        other = mix_of()
        other.id = "suggested"
        home = [row("home/OTHER", other), row("pages/HISTORY_MIXES/all", mix_of())]
        session = SimpleNamespace(
            request=SimpleNamespace(request=request),
            home=lambda: SimpleNamespace(categories=home),
        )
        return regions.count_countries(regions.own_songs(session, saved, playlists))

    def test_history_saved_songs_and_playlists_are_counted_once(self):
        lists = {
            "mixes/themix/items": [AUSTRIAN, GERMAN, AMERICAN, None],
            "playlists/mine/items": [AUSTRIAN, "USAM17500078"],
        }
        saved = [song(1, GERMAN), song(2, "DEZC62618893"), song(3)]
        counts = self.count(lists, saved, [SimpleNamespace(id="mine")])
        self.assertEqual(counts, {"AT": 1, "DE": 2, "US": 2})

    def test_a_list_that_fails_is_left_out(self):
        lists = {
            "mixes/themix/items": [AUSTRIAN],
            "playlists/mine/items": OSError(),
        }
        with self.assertLogs(regions.logger, "ERROR"):
            counts = self.count(lists, playlists=[SimpleNamespace(id="mine")])
        self.assertEqual(counts, {"AT": 1})


KPOP, POP = "154", "1"


def genres_answer(genres):
    """TIDAL's answer about the genres of songs: genre ids by song id"""
    data = [
        {
            "id": str(i),
            "relationships": {
                "genres": {"data": [{"id": g, "type": "genres"} for g in ids]}
            },
        }
        for i, ids in genres.items()
    ]
    return {"data": data}


class GenresTest(RegionsTest):
    """TIDAL gives songs genres; those tied to a place can be skipped"""

    def setUp(self):
        super().setUp()
        regions.set_skipped([], False, [KPOP])
        self.genres = {}
        self.asked = []

        def request(method, path, params, base_url=None):
            self.assertEqual(
                (path, base_url), ("tracks", "https://openapi.tidal.com/v2/")
            )
            ids = [int(i) for i in params["filter[id]"].split(",")]
            self.asked.append(ids)
            answer = genres_answer({i: self.genres[i] for i in ids if i in self.genres})
            return Mock(json=lambda: answer)

        self.session = SimpleNamespace(
            request=SimpleNamespace(request=request), country_code="GB"
        )

    def test_a_picked_genre_is_skipped(self):
        regions._genres.update({1: frozenset({KPOP, POP}), 2: frozenset({POP})})
        self.assertTrue(regions.is_skipped(song(1, GERMAN)))
        self.assertFalse(regions.is_skipped(song(2, GERMAN)))
        # Not known: not skipped
        self.assertFalse(regions.is_skipped(song(3, GERMAN)))

    def test_only_genres_of_a_place_can_be_picked(self):
        regions.set_skipped([], False, [POP])
        self.assertFalse(regions.is_on())
        regions._genres[1] = frozenset({POP})
        self.assertFalse(regions.is_skipped(song(1)))

    def test_every_genre_has_a_name(self):
        names = regions.genre_names()
        self.assertEqual(names.keys(), regions.GENRES.keys())
        self.assertEqual(len(set(names.values())), len(names))
        self.assertNotIn(POP, names)

    def test_asked_for_a_few_at_a_time_and_only_once(self):
        self.genres = {i: [KPOP] if i % 2 else [POP] for i in range(1, 25)}
        tracks = [song(i, GERMAN) for i in range(1, 26)]
        self.assertTrue(regions.missing_details(tracks))
        regions.fill_details(self.session, "themix", tracks)
        self.assertEqual([len(a) for a in self.asked], [20, 5])
        self.assertFalse(regions.missing_details(tracks))
        skipped = [t.id for t in tracks if regions.is_skipped(t)]
        self.assertEqual(skipped, list(range(1, 25, 2)))
        # Song 25 has no genre: not asked about again
        regions.fill_details(self.session, "themix", [song(25, GERMAN)])
        self.assertEqual(len(self.asked), 2)

    def test_not_asked_for_without_genres(self):
        regions.set_skipped(["AT"], True)
        regions.fill_details(self.session, "themix", [song(1, GERMAN)])
        self.assertEqual(self.asked, [])

    def test_no_answer_skips_nothing_and_is_asked_again(self):
        self.session.request.request = Mock(side_effect=OSError)
        tracks = [song(1, GERMAN)]
        with self.assertLogs(regions.logger, "ERROR"):
            regions.fill_details(self.session, "themix", tracks)
        self.assertFalse(regions.is_skipped(tracks[0]))
        self.assertTrue(regions.missing_details(tracks))

    def test_own_songs_counted_by_genre(self):
        self.genres = {1: [KPOP, POP], 2: [POP], 3: [KPOP, "132"]}
        songs = {"KRA111111111": 1, "USA222222222": 2, "KRA333333333": 3}
        counts = regions.count_genres(self.session, songs)
        self.assertEqual(counts, {KPOP: 2, "132": 1})


class Player(PlayerObject):
    """The player's lists, without the sound"""

    def __init__(self, shuffle=False):
        GObject.Object.__init__(self)
        for name in (
            "queue",
            "played_songs",
            "_tracks_to_play",
            "_shuffled_tracks_to_play",
            "_play_order",
            "tracks_to_play",
        ):
            setattr(self, name, [])
        self.list_request = 0
        self.play_source = self.current_mix_album_playlist = None
        self._autoplay_sources = {}
        self._autoplay_loading_for = self._rest_request = None
        self._asked_track = self._started_with = None
        self.playing_track = None
        self.playing_from_queue = False
        self._shuffle = shuffle
        self._repeat_type = RepeatType.NONE
        self.autoplay = False

    shuffle = property(lambda self: self._shuffle)
    playing = property(lambda self: True, lambda self, value: None)

    def play_track(self, track, *args):
        self.playing_track = track

    def _remember_source(self, track):
        pass

    def _add_to_history(self, track):
        pass

    def _on_upcoming_changed(self):
        pass

    def _update_can_go_next(self):
        pass

    def emit(self, *args):
        pass


class PlayingTest(RegionsTest):
    def setUp(self):
        super().setUp()
        self.tracks = [
            song(1, AUSTRIAN),
            song(2, GERMAN),
            song(3, AUSTRIAN),
            song(4, AMERICAN),
            song(5),
        ]
        self.player = Player()
        for name, value in (("session", Mock()), ("player_object", self.player)):
            patcher = patch.object(player_object.utils, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        # No answer about the songs without an ISRC
        regions._isrcs[5] = None
        self.threads = set(threading.enumerate())
        ai.set_hidden(False)

    def played(self):
        upcoming = self.player.tracks_to_play
        return [t.id for t in [self.player.playing_track, *upcoming]]

    def test_a_mix_is_played_without_the_skipped_songs(self):
        mix = mix_of(*self.tracks)
        self.player.play_this(mix, 0, self.player.get_track_list(mix))
        self.assertEqual(self.played(), [2, 4, 5])

    def test_a_song_clicked_in_a_mix_always_plays(self):
        self.player.play_this(self.tracks, 2, source=mix_of(*self.tracks))
        self.assertEqual(self.played(), [3, 4, 5])
        self.assertEqual([t.id for t in self.player._play_order], [2, 3, 4, 5])

    def test_also_with_shuffle(self):
        self.player = Player(shuffle=True)
        self.player.play_this(self.tracks, 2, source=mix_of(*self.tracks))
        self.assertEqual(self.played()[0], 3)
        self.assertEqual(sorted(self.played()[1:]), [2, 4, 5])

    def test_songs_albums_and_playlists_are_never_skipped(self):
        session = tidalapi.Session()
        album = Album(session, None)
        playlist = Playlist(session, None)
        for source in (album, playlist, None):
            for thing in (album, playlist):
                thing.tracks = lambda *a, **k: list(self.tracks)
            if source is not None:
                self.player.play_this(source)
                self.assertEqual(self.played(), [1, 2, 3, 4, 5])
            self.player.play_this(self.tracks, 0, source=source)
            self.assertEqual(self.played(), [1, 2, 3, 4, 5])
        self.player.play_this(self.tracks[0])
        self.assertEqual(self.played(), [1])

    def test_picking_a_region_while_a_mix_plays(self):
        regions.set_skipped([], False)
        self.player.play_this(self.tracks, 0, source=mix_of(*self.tracks))
        by_hand = song(6, AUSTRIAN)
        queued = song(7, AUSTRIAN)
        self.player.add_to_end([by_hand])
        self.player.queue.append(queued)
        regions.set_skipped(["AT"], False)
        self.player.skip_regions()
        self.settle()
        # The one playing, the one added by hand and the queue stay
        self.assertEqual(self.played(), [1, 2, 4, 5, 6])
        self.assertEqual(self.player.queue, [queued])

    def test_picking_a_region_while_an_album_plays(self):
        regions.set_skipped([], False)
        album = Album(tidalapi.Session(), None)
        self.player.play_this(self.tracks, 0, source=album)
        regions.set_skipped(["AT"], False)
        self.player.skip_regions()
        self.settle()
        self.assertEqual(self.played(), [1, 2, 3, 4, 5])

    def test_isrcs_not_known_yet_when_a_mix_song_is_clicked(self):
        tracks = [song(11), song(12), song(13)]
        found = {11: AUSTRIAN, 12: AUSTRIAN, 13: GERMAN}
        with patch.object(regions, "_ask", return_value=found):
            self.player.play_this(tracks, 0, source=mix_of(*tracks))
            self.assertEqual(self.played(), [11, 12, 13])
            self.settle()
        self.assertEqual(self.played(), [11, 13])

    def test_genres_not_known_yet_when_a_mix_song_is_clicked(self):
        regions.set_skipped([], False, [KPOP])
        tracks = [song(11, GERMAN), song(12, GERMAN), song(13, GERMAN)]

        def fetch(session, ids):
            regions._genres.update({i: frozenset({KPOP}) for i in ids if i != 13})
            regions._genres.update({i: frozenset({POP}) for i in ids if i == 13})

        with patch.object(regions, "fetch_genres", side_effect=fetch):
            self.player.play_this(tracks, 0, source=mix_of(*tracks))
            self.assertEqual(self.played(), [11, 12, 13])
            self.settle()
        # The K-pop song clicked keeps playing
        self.assertEqual(self.played(), [11, 13])

    def test_autoplay_leaves_them_out(self):
        # Its own ISRC: autoplay leaves out the same recording anyway
        last = song(20, "SEXEN1700601", title="The last one")
        radio = mix_of(*(song(t.id, t.isrc, f"Song {t.id}") for t in self.tracks))
        asked = SimpleNamespace(get_radio_mix=lambda: radio)
        self.player.autoplay = True
        self.player.playing_track = last
        with patch.object(player_object.utils, "get_track", return_value=asked):
            with patch.object(
                player_object.utils, "is_hidden_track", return_value=False
            ):
                self.player._autoplay_if_ending()
                self.settle()
        self.assertEqual(self.played(), [20, 2, 4, 5])

    def settle(self):
        for thread in set(threading.enumerate()) - self.threads:
            thread.join(5)
        while GLib.MainContext.default().iteration(False):
            pass


if __name__ == "__main__":
    unittest.main()
