# What High Tide asks a Google Cast device to do, with a pretend connection that
# notes each request: nothing goes over the network.

import unittest

import support  # noqa: F401

from high_tide.lib import cast


class PretendConnection:
    closed = False

    def __init__(self):
        self.media_status = {"mediaSessionId": 7}
        self.sent = []

    def request(self, namespace, destination, payload, timeout=cast.TIMEOUT):
        self.sent.append((namespace, payload))
        return {}

    def connect(self, transport):
        pass


class CastSeekTest(unittest.TestCase):
    def setUp(self):
        self.connection = PretendConnection()
        self.device = cast.CastDevice(uuid="test", name="Test TV", host="127.0.0.1")
        self.device._session = lambda launch=True: (self.connection, "transport-1")

    def test_seek_keeps_the_device_paused_or_playing(self):
        # A seek with resumeState PLAYBACK_START starts a paused device: moving the
        # slider while paused made the TV play while High Tide showed paused
        self.device.seek(42.5)
        namespace, payload = self.connection.sent[-1]
        self.assertEqual(namespace, cast.NS_MEDIA)
        self.assertEqual(payload["type"], "SEEK")
        self.assertEqual(payload["currentTime"], 42.5)
        self.assertEqual(payload["mediaSessionId"], 7)
        self.assertNotIn("resumeState", payload)


class CastStateTest(unittest.TestCase):
    """What High Tide makes of the device's state after it was given a track"""

    def state(self, player_state, idle_reason=None) -> str:
        connection = PretendConnection()
        connection.media_session_id = 7
        connection.media_status = {"mediaSessionId": 7, "playerState": player_state}
        connection.idle_reason = idle_reason
        device = cast.CastDevice(uuid="test", name="Test TV", host="127.0.0.1")
        device._session = lambda launch=True: (connection, "transport-1")
        device._connection = connection
        device._media_session = 7
        return device.get_state()

    def test_a_track_it_couldnt_play_is_an_error(self):
        # Mapped to STOPPED before: a track that never started left High Tide
        # showing it playing for good, and one that broke off said another app
        # was playing
        self.assertEqual(self.state("IDLE", "ERROR"), "ERROR")

    def test_a_track_that_finished_by_itself(self):
        connection = PretendConnection()
        device = cast.CastDevice(uuid="test", name="Test TV", host="127.0.0.1")
        device._connection = connection
        for reason, ended in (("FINISHED", True), ("CANCELLED", False), (None, False)):
            with self.subTest(reason=reason):
                connection.idle_reason = reason
                self.assertEqual(device.ended_by_itself(), ended)

    def test_other_states(self):
        self.assertEqual(self.state("PLAYING"), "PLAYING")
        self.assertEqual(self.state("PAUSED"), "PAUSED_PLAYBACK")
        self.assertEqual(self.state("BUFFERING"), "TRANSITIONING")
        self.assertEqual(self.state("IDLE", "FINISHED"), "STOPPED")
        self.assertEqual(self.state("IDLE", "INTERRUPTED"), "TAKEN_OVER")
        self.assertEqual(self.state("IDLE", "CANCELLED"), "TAKEN_OVER")


class CastPlayerGoneTest(unittest.TestCase):
    """The media player High Tide was playing in isn't open on the device any
    more: closed by the device, or replaced by another app"""

    def state(self, apps) -> str:
        connection = PretendConnection()
        connection.media_session_id = 7
        connection.idle_reason = None
        connection.receiver_status = {"applications": apps}
        device = cast.CastDevice(uuid="test", name="Test TV", host="127.0.0.1")
        device._connection = connection
        device._transport = "transport-1"
        device._media_session = 7
        return device.get_state()

    def test_nothing_open_is_the_player_closing(self):
        # As the test TV (an Android TV emulator) reports it
        self.assertEqual(self.state([]), "CLOSED")

    def test_only_the_idle_screen_is_the_player_closing(self):
        idle = {"appId": cast.IDLE_SCREEN, "isIdleScreen": True, "transportId": "t2"}
        self.assertEqual(self.state([idle]), "CLOSED")

    def test_another_app_open_is_a_take_over(self):
        other = {"appId": "233637DE", "transportId": "t3"}
        self.assertEqual(self.state([other]), "TAKEN_OVER")

    def test_its_own_player_still_open(self):
        player = {"appId": cast.DEFAULT_MEDIA_RECEIVER, "transportId": "transport-1"}
        self.assertEqual(self.state([player]), "STOPPED")


if __name__ == "__main__":
    unittest.main()
