import unittest

import support  # noqa: F401

from high_tide.lib import dlna

SCPD = """<?xml version="1.0"?>
<scpd xmlns="urn:schemas-upnp-org:service-1-0"><serviceStateTable>
<stateVariable sendEvents="no"><name>Mute</name><dataType>boolean</dataType></stateVariable>
<stateVariable sendEvents="no"><name>Volume</name><dataType>ui2</dataType>
<allowedValueRange><minimum>{low}</minimum><maximum>{high}</maximum><step>1</step></allowedValueRange>
</stateVariable></serviceStateTable></scpd>"""


class VolumeRangeTest(unittest.TestCase):
    def test_reads_the_range(self):
        self.assertEqual(dlna.parse_volume_range(SCPD.format(low=0, high=30).encode()), (0, 30))

    def test_no_range_or_a_broken_one_is_0_to_100(self):
        no_range = b'<scpd xmlns="urn:schemas-upnp-org:service-1-0"><serviceStateTable><stateVariable><name>Volume</name></stateVariable></serviceStateTable></scpd>'
        self.assertEqual(dlna.parse_volume_range(no_range), (0, 100))
        self.assertEqual(dlna.parse_volume_range(SCPD.format(low=5, high=5).encode()), (0, 100))
        self.assertEqual(dlna.parse_volume_range(SCPD.format(low="x", high=30).encode()), (0, 100))


class ScaledVolumeTest(unittest.TestCase):
    """The slider goes from 0 to 100 whatever the device's own range: a device
    going to 30 got 30 at a third of the slider and refused anything above"""

    def renderer(self, low, high, current=None):
        r = dlna.Renderer(udn="u", name="Speaker", location="http://x/", av_transport_url="http://x/a",
                          rendering_control_url="http://x/r")
        r._volume_range = (low, high)
        self.sent = []

        def call(url, service, action, args):
            self.sent.append((action, args))
            return {"CurrentVolume": str(current)} if action == "GetVolume" else {}

        r._call = call
        return r

    def test_sends_its_own_range(self):
        r = self.renderer(0, 30)
        for slider, device in ((100, 30), (50, 15), (0, 0), (10, 3)):
            r.set_volume(slider)
            self.assertEqual(self.sent[-1][1]["DesiredVolume"], device)

    def test_reads_its_own_range(self):
        for device, slider in ((30, 100), (15, 50), (0, 0), (3, 10)):
            self.assertEqual(self.renderer(0, 30, device).get_volume(), slider)

    def test_0_to_100_is_unchanged(self):
        r = self.renderer(0, 100, 42)
        self.assertEqual(r.get_volume(), 42)
        r.set_volume(73)
        self.assertEqual(self.sent[-1][1]["DesiredVolume"], 73)

    def test_a_range_not_from_0(self):
        r = self.renderer(10, 60, 35)
        self.assertEqual(r.get_volume(), 50)
        r.set_volume(100)
        self.assertEqual(self.sent[-1][1]["DesiredVolume"], 60)


if __name__ == "__main__":
    unittest.main()
