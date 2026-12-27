# Searches in the app (playlists and other lists, the playlists in a song's menu, the
# regions to skip) find names with accents typed without them, and the other way
# round (#690). Only capitals were ignored: "the marias" didn't find "The Marías".

import unittest
from types import SimpleNamespace

import support  # noqa: F401

from high_tide.lib import utils


class SearchAccentsTest(unittest.TestCase):
    def finds(self, query, name):
        return utils.search_text(query) in utils.search_text(name)

    def test_accents_dont_matter(self):
        for query, name in (
            ("the marias", "The Marías"),
            ("the marías", "The Marias"),
            ("rosalia", "ROSALÍA"),
            ("sigur ros", "Sigur Rós"),
            ("stefan", "\u0218tefan"),
            ("tieng viet", "Ti\u1ebfng Vi\u1ec7t"),
            # The accent as a character of its own
            ("marias", "Mari\u0301as"),
            ("istanbul", "\u0130stanbul"),
        ):
            self.assertTrue(self.finds(query, name), (query, name))

    def test_letters_typed_another_way(self):
        for query, name in (
            ("mo", "MØ"),
            ("lodz", "Łódź"),
            ("strasse", "Straße"),
            ("aegir", "Ægir"),
            ("don't", "Don\u2019t"),
            ("don\u2019t", "Don't"),
        ):
            self.assertTrue(self.finds(query, name), (query, name))

    def test_other_letters_still_matter(self):
        for query, name in (
            ("marios", "The Marías"),
            ("か", "が"),
            ("ハ", "パ"),
            ("하", "한국"),
        ):
            self.assertFalse(self.finds(query, name), (query, name))
        for name in ("夜に駆ける", "가을", "Кино", "हिन्दी", "مرحبا"):
            self.assertTrue(self.finds(name, name), name)

    def test_nothing_typed_or_no_name(self):
        self.assertEqual(utils.search_text(None), "")
        self.assertTrue(self.finds("", "The Marías"))

    def test_a_song_is_found_by_any_of_its_names(self):
        song = SimpleNamespace(
            full_name="Déjà Vu",
            name="Déjà Vu",
            artists=[SimpleNamespace(name="Beyoncé")],
            album=SimpleNamespace(name="Björk Día"),
        )
        for query in ("deja vu", "beyonce", "bjork dia", "BEYONCÉ"):
            self.assertTrue(utils.matches_search(song, utils.search_text(query)), query)
        self.assertFalse(utils.matches_search(song, utils.search_text("marias")))


if __name__ == "__main__":
    unittest.main()
