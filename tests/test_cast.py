# What High Tide asks a Google Cast device to do, with a pretend connection that
# notes each request: nothing goes over the network.

import unittest

import support  # noqa: F401

from high_tide.lib import cast


class PretendConnection:
    def __init__(self):
        self.media_status = {"mediaSessionId": 7}
        self.sent = []

    def request(self, namespace, destination, payload, timeout=cast.TIMEOUT):
        self.sent.append((namespace, payload))
        return {}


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


if __name__ == "__main__":
    unittest.main()
