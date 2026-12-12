# Searching for DLNA and Cast devices goes out on every network this computer is
# on, not only the one the default route leads to (a VPN, Wi-Fi and a cable).

import socket
import unittest

import support  # noqa: F401

from high_tide.lib import dlna


class PretendSocket:
    def __init__(self, fail_on=()):
        self.sent = []
        self.via = None
        self.fail_on = fail_on

    def setsockopt(self, level, option, value):
        if option == socket.IP_MULTICAST_IF:
            self.via = socket.inet_ntoa(value)

    def sendto(self, data, destination):
        if self.via in self.fail_on:
            raise OSError("Network is unreachable")
        self.sent.append((self.via, data, destination))


class SearchEverywhereTest(unittest.TestCase):
    def setUp(self):
        self._local_addresses = dlna.local_addresses

    def tearDown(self):
        dlna.local_addresses = self._local_addresses

    def test_sent_out_of_every_network(self):
        dlna.local_addresses = lambda: ["10.8.0.2", "192.168.1.20"]
        sock = PretendSocket()
        dlna.send_everywhere(sock, b"search", dlna.SSDP_ADDRESS)
        self.assertEqual(
            [via for via, _data, _to in sock.sent], ["10.8.0.2", "192.168.1.20"]
        )

    def test_a_network_it_cant_send_on_is_skipped(self):
        dlna.local_addresses = lambda: ["10.8.0.2", "192.168.1.20"]
        sock = PretendSocket(fail_on=("10.8.0.2",))
        dlna.send_everywhere(sock, b"search", dlna.SSDP_ADDRESS)
        self.assertEqual([via for via, _data, _to in sock.sent], ["192.168.1.20"])

    def test_no_network_list_goes_the_default_way(self):
        dlna.local_addresses = lambda: []
        sock = PretendSocket()
        dlna.send_everywhere(sock, b"search", dlna.SSDP_ADDRESS)
        self.assertEqual([via for via, _data, _to in sock.sent], ["0.0.0.0"])

    def test_local_addresses_leave_out_the_loopback(self):
        addresses = self._local_addresses()
        self.assertFalse(any(a.startswith("127.") for a in addresses))


if __name__ == "__main__":
    unittest.main()
