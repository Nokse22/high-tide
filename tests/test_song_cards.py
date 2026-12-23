# A song's card looks like an album's, but a click on it started the song right away
# instead of opening a page. It opens the song's album, and its play button, which
# plays the song, stays visible so songs can be told from albums. The card is a
# stand-in: a real one needs a screen.

import importlib
import unittest
from types import SimpleNamespace
from unittest import mock

import support  # noqa: F401
from tidalapi.album import Album
from tidalapi.media import Track

from high_tide.lib import utils

card_widget = importlib.import_module("high_tide.widgets.card_widget")
Card = card_widget.HTCardWidget


def item_of(kind, item_id, **values):
    item = kind.__new__(kind)
    item.id = item_id
    for name, value in values.items():
        setattr(item, name, value)
    return item


class SongCardsTest(unittest.TestCase):
    def setUp(self):
        self.player = mock.Mock()
        patcher = mock.patch.object(utils, "player_object", self.player, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def card(self, item, action=None):
        return SimpleNamespace(
            item=item,
            action=action,
            activate_action=mock.Mock(),
            play_revealer=mock.Mock(),
            more_revealer=mock.Mock(),
        )

    def opened(self, card):
        Card._on_click(card)
        card.activate_action.assert_called_once()
        name, target = card.activate_action.call_args.args
        return name, target.get_string()

    def test_a_click_on_a_song_opens_its_album(self):
        song = item_of(Track, 1, album=SimpleNamespace(id=42))
        self.assertEqual(self.opened(self.card(song)), ("win.push-album-page", "42"))
        self.player.play_this.assert_not_called()

    def test_a_click_on_an_album_opens_it(self):
        card = self.card(item_of(Album, 7), "win.push-album-page")
        self.assertEqual(self.opened(card), ("win.push-album-page", "7"))

    def test_only_a_song_keeps_its_play_button_without_the_pointer(self):
        for item, shown in ((item_of(Track, 1), True), (item_of(Album, 7), False)):
            card = self.card(item)
            Card._on_leave(card)
            card.play_revealer.set_reveal_child.assert_called_once_with(shown)
            card.more_revealer.set_reveal_child.assert_called_once_with(False)


if __name__ == "__main__":
    unittest.main()
