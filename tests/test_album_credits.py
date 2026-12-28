# Album Info shows TIDAL's credits of the album as a whole together with those of its
# songs: each once, what every song shares with the album, and the roles in order.

import unittest

import support  # noqa: F401

from high_tide.lib import utils  # noqa: F401  (before the pages, which need it)
from high_tide.pages.credits_page import _each_once, _role_order, merge_credits


def credits(**roles):
    """TIDAL's answer: bass_guitar="Ann, Bob" is the role "Bass guitar" of two people"""
    return [
        {
            "type": role.replace("_", " ").capitalize(),
            "contributors": [{"name": name} for name in names.split(", ")],
        }
        for role, names in roles.items()
    ]


def shown(credits):
    return {c["type"]: ", ".join(p["name"] for p in c["contributors"]) for c in credits}


def merge(album, *songs, artists=()):
    whole, rest = merge_credits(album, list(songs), list(artists))
    return shown(whole), [shown(song) for song in rest]


class MergeCreditsTest(unittest.TestCase):
    def test_the_albums_own_credits_are_added(self):
        self.assertEqual(
            merge(credits(drums="Ann"), credits(composer="Bob"), credits(composer="Cy")),
            ({"Drums": "Ann"}, [{"Composer": "Bob"}, {"Composer": "Cy"}]),
        )

    def test_the_same_on_every_song_shows_once(self):
        song = credits(composer="Bob, Cy", music_publisher="Dee")
        self.assertEqual(
            merge([], song, song),
            ({"Composer": "Bob, Cy", "Music publisher": "Dee"}, [{}, {}]),
        )

    def test_a_role_shared_only_in_part_stays_with_the_songs(self):
        songs = [credits(composer="Bob"), credits(composer="Bob, Cy")]
        self.assertEqual(
            merge([], *songs), ({}, [{"Composer": "Bob"}, {"Composer": "Bob, Cy"}])
        )

    def test_a_song_without_the_credit(self):
        self.assertEqual(
            merge([], credits(composer="Bob"), []), ({}, [{"Composer": "Bob"}, {}])
        )

    def test_a_job_called_otherwise_on_the_songs(self):
        song = credits(drum_kit="Ann", lead_vocalist="Bob")
        self.assertEqual(
            merge(credits(drums="Ann", vocals="Bob"), song, song),
            ({"Drums": "Ann", "Vocals": "Bob"}, [{}, {}]),
        )

    def test_a_job_on_some_songs_only_shows_with_those(self):
        self.assertEqual(
            merge(credits(drums="Ann, Bob"), credits(drum_kit="Ann"), []),
            ({"Drums": "Bob"}, [{"Drum kit": "Ann"}, {}]),
        )

    def test_people_of_both_lists_share_a_row(self):
        song = credits(bass_guitar="Bob")
        self.assertEqual(
            merge(credits(bass="Ann"), song, song), ({"Bass": "Ann, Bob"}, [{}, {}])
        )

    def test_one_job_under_two_names(self):
        song = credits(guitar="Ann", electric_guitar="Ann")
        self.assertEqual(merge([], song, song), ({"Guitar": "Ann"}, [{}, {}]))

    def test_the_albums_artist_is_left_out(self):
        self.assertEqual(
            merge(credits(primary_artist="Ann, Bob"), [], artists=["Ann"]),
            ({"Primary artist": "Bob"}, [{}]),
        )

    def test_links_and_tidals_answers_are_kept(self):
        album = [{"type": "Bass", "contributors": [{"name": "Ann", "id": 1}]}]
        song = [{"type": "Bass guitar", "contributors": [{"name": "Bob", "id": 2}]}]
        whole, _songs = merge_credits(album, [song, song], [])
        self.assertEqual([p["id"] for p in whole[0]["contributors"]], [1, 2])
        self.assertEqual(len(album[0]["contributors"]), 1)

    def test_nothing_at_all(self):
        self.assertEqual(merge([]), ({}, []))


class EachOnceTest(unittest.TestCase):
    def test_a_name_in_other_capitals(self):
        new, old = {"name": "Ann b", "id": 9}, {"name": "Ann B", "id": 3}
        other, unlinked = {"name": "Cy"}, {"name": "ANN B"}
        self.assertEqual(_each_once([new, other, old]), [old, other])
        self.assertEqual(_each_once([old, new, unlinked]), [old])
        self.assertEqual(_each_once([unlinked, new]), [new])


class RoleOrderTest(unittest.TestCase):
    def test_musicians_then_writers_production_engineers_artwork_and_label(self):
        groups = (
            ("Vocals (Background)", "Harmonica", "Featured Artist", "Orchestra"),
            ("Composer", "Lyricist", "RecordingArranger"),
            ("Producer", "Executive Producer", "Programmer"),
            ("Recording Engineer", "Vocal Engineer", "Mixing Assistant"),
            ("Art Direction", "Logo Design", "Photography"),
            ("Record Label", "Music Publisher", "A&R"),
        )
        for order, roles in enumerate(groups):
            for role in roles:
                self.assertEqual(_role_order({"type": role}), order, role)


if __name__ == "__main__":
    unittest.main()
