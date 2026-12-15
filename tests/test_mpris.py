import unittest
from unittest.mock import Mock, patch

import gi
import support  # noqa: F401

gi.require_version("Gdk", "4.0")
from gi.repository import Gio  # noqa: E402

from high_tide.mpris import MPRIS  # noqa: E402


class MprisTest(unittest.TestCase):
    def test_player_is_ready_when_the_bus_name_is_requested(self):
        # A shell can send GetAll as soon as it sees the new name.
        registered = set()

        def register(object_path, interface_info, method_call_closure):
            if object_path == "/org/mpris/MediaPlayer2":
                registered.add(interface_info.name)

        def request_name(*args):
            self.assertIn("org.freedesktop.DBus.Properties", registered)
            self.assertIn("org.mpris.MediaPlayer2", registered)
            self.assertIn("org.mpris.MediaPlayer2.Player", registered)

        bus = Mock(register_object=register)
        own_name = Mock(side_effect=request_name)
        with (
            patch.object(Gio, "bus_get_sync", return_value=bus),
            patch.object(Gio, "bus_own_name_on_connection", own_name),
            patch.object(MPRIS, "start_length_updates"),
        ):
            MPRIS(Mock(playing_track=None), Mock())
        own_name.assert_called_once()


if __name__ == "__main__":
    unittest.main()
