# dlna.py
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Playing on DLNA (UPnP AV) speakers, TVs and streamers on the local network.

The speaker can't play TIDAL's streams itself, so each track is turned into a
FLAC file, served from a small web server here, and the speaker is told to play
that file's address.
"""

import html
import logging
import os
import re
import secrets
import select
import socket
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

logger = logging.getLogger(__name__)

SSDP_ADDRESS = ("239.255.255.250", 1900)
# High Tide's own port, always the same so a firewall can let it in (README: High
# Tide doesn't find my speaker or TV): devices fetch songs from it (TCP), and DLNA
# devices answer searches to it (UDP). Below the range Linux hands out as random
# ports, and clear of known ones (8009 Chromecast, 8096 Jellyfin...)
PORT = 24879
RENDERER_TYPE = "urn:schemas-upnp-org:device:MediaRenderer:1"
AV_TRANSPORT = "urn:schemas-upnp-org:service:AVTransport"
RENDERING_CONTROL = "urn:schemas-upnp-org:service:RenderingControl"
CONNECTION_MANAGER = "urn:schemas-upnp-org:service:ConnectionManager"


@dataclass(frozen=True)
class AudioFormat:
    """A file format songs are sent to devices in"""

    extension: str
    # The content type, as the device spells it when it listed it
    mime: str
    # GStreamer elements that make it from decoded audio
    encoder: str
    # Sample rates the device named for it, none: any
    rates: tuple = ()
    # FLAC from the music cache may be copied out as it is (copy_flac): DLNA devices
    # play it, but the Google TV receiver crashed on a seek in such a file
    copy: bool = False

    @property
    def file_suffix(self) -> str:
        """For the prepared files: a song converted for a device that names rates
        isn't the same file as one at its own rate, nor is a copied one"""
        if self.rates:
            return f"{max(self.rates) // 1000}k.{self.extension}"
        if self.copy:
            return f"copy.{self.extension}"
        return self.extension


FLAC = AudioFormat("flac", "audio/flac", "flacenc")
# For Google Cast devices: Google lists FLAC up to 96 kHz for its speakers, and no
# Cast device is known to play more. A song above is resampled to the closest rate
# (192 kHz -> 96 kHz), one at any of these rates is left alone
CAST_RATES = (44100, 48000, 88200, 96000)
CAST_FLAC = AudioFormat(
    "flac",
    "audio/flac",
    "audioresample ! audio/x-raw,rate={44100,48000,88200,96000} ! flacenc",
    CAST_RATES,
)
# For DLNA devices (pick_format): cached FLAC copied out instead of encoded again
FLAC_COPY = AudioFormat("flac", "audio/flac", "flacenc", copy=True)
# Lossless first; MP3 for devices that play neither
FALLBACKS = [
    (FLAC, ("audio/flac", "audio/x-flac")),
    (AudioFormat("wav", "audio/wav", "wavenc"), ("audio/wav", "audio/x-wav", "audio/wave")),
    (
        AudioFormat(
            "mp3",
            "audio/mpeg",
            "audioresample ! audio/x-raw,rate=44100 ! lamemp3enc target=bitrate bitrate=320 cbr=true",
        ),
        ("audio/mpeg", "audio/mp3", "audio/x-mpeg"),
    ),
]
# Seconds after a load before a track this app didn't send counts as another app's
LOAD_GRACE = 10
# Seconds a device gets to fetch anything from this computer after being told to
# play: nothing by then is a firewall or another network, not a slow start
REACH_TIMEOUT = 12
# README section on devices not found or not reaching this computer
HELP_URL = "https://github.com/Nokse22/high-tide#high-tide-doesnt-find-my-speaker-or-tv"
DEVICE_NS = "{urn:schemas-upnp-org:device-1-0}"
SERVICE_NS = "{urn:schemas-upnp-org:service-1-0}"
TIMEOUT = 5


class DlnaError(Exception):
    pass


class Refused(DlnaError):
    """The device answered, with an error: it can be reached from here"""


@dataclass
class Renderer:
    """A device that can play audio from an address it's given"""

    udn: str
    name: str
    location: str
    av_transport_url: str
    rendering_control_url: str | None
    # Where to ask which formats it plays (see audio_format), if it says
    connection_manager_url: str | None = field(default=None, compare=False)
    # Where it describes its volume control, for the range of its volume
    rendering_control_scpd: str | None = field(default=None, compare=False)
    _volume_range: tuple[int, int] | None = field(default=None, compare=False, repr=False)
    _audio_format: AudioFormat | None = field(default=None, compare=False, repr=False)
    # The address of the track loaded here, and the one the device last reported
    _loaded_url: str | None = field(default=None, compare=False, repr=False)
    # Every address sent: right after a new one, some devices (Kodi) still report the
    # previous track's for a moment, which is no other app taking over
    _sent_urls: set[str] = field(default_factory=set, compare=False, repr=False)
    _track_uri: str | None = field(default=None, compare=False, repr=False)
    # Whether the device reported a track this app sent since the last load, and when
    # that load was: until then it can still report the track it had before
    _seen_ours: bool = field(default=False, compare=False, repr=False)
    _loaded_at: float = field(default=0.0, compare=False, repr=False)

    @property
    def host(self) -> str:
        return urllib.parse.urlparse(self.location).hostname or ""

    def _call(self, url: str, service: str, action: str, args: dict) -> dict:
        arguments = "".join(
            f"<{name}>{html.escape(str(value), quote=False)}</{name}>"
            for name, value in args.items()
        )
        body = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
            f'<s:Body><u:{action} xmlns:u="{service}">{arguments}</u:{action}>'
            "</s:Body></s:Envelope>"
        ).encode()
        request = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": 'text/xml; charset="utf-8"',
                "SOAPACTION": f'"{service}#{action}"',
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                reply = response.read()
        except urllib.error.HTTPError as e:
            reply = e.read()
            code = re.search(rb"<errorCode>(\d+)</errorCode>", reply)
            text = re.search(rb"<errorDescription>([^<]*)<", reply)
            raise Refused(
                f"{action} failed: {code.group(1).decode() if code else e.code} "
                f"{text.group(1).decode() if text else ''}".strip()
            ) from e
        except OSError as e:
            raise DlnaError(f"{action} failed: {e}") from e
        result = {}
        for element in ET.fromstring(reply).iter():
            if element.tag.endswith(f"{action}Response"):
                for child in element:
                    result[child.tag.split("}")[-1]] = child.text or ""
        return result

    def _transport(self, action: str, **args) -> dict:
        service = f"{AV_TRANSPORT}:1"
        return self._call(
            self.av_transport_url, service, action, {"InstanceID": 0, **args}
        )

    def set_uri(self, url: str, metadata: str) -> None:
        self._transport("SetAVTransportURI", CurrentURI=url, CurrentURIMetaData=metadata)
        self._loaded_url = url
        self._sent_urls.add(url)
        self._track_uri = None
        self._seen_ours = False
        self._loaded_at = time.monotonic()

    def load(self, url: str, mime: str, track, cover_url: str | None = None) -> None:
        """Load a track, play() starts it"""
        self.set_uri(url, track_metadata(track, url, mime, cover_url))

    def audio_format(self) -> AudioFormat:
        """The format to send songs in: FLAC if the device plays it (or says it
        plays anything, or doesn't say), else WAV, else MP3. Asked once."""
        if self._audio_format is None:
            self._audio_format = pick_format(self._accepted_types())
            logger.info(f"{self.name}: sending {self._audio_format.extension}")
        return self._audio_format

    def known_audio_format(self) -> AudioFormat:
        """audio_format's answer if it was asked already, without asking"""
        return self._audio_format or FLAC_COPY

    def _accepted_types(self) -> list[str] | None:
        """The content types the device lists as playable, None if it doesn't say"""
        if not self.connection_manager_url:
            return None
        try:
            reply = self._call(
                self.connection_manager_url,
                f"{CONNECTION_MANAGER}:1",
                "GetProtocolInfo",
                {},
            )
        except DlnaError as e:
            logger.info(f"{self.name} didn't say which formats it plays: {e}")
            return None
        # "http-get:*:audio/x-flac:*,http-get:*:audio/mpeg:DLNA.ORG_PN=MP3,..."
        types = []
        for entry in (reply.get("Sink") or "").split(","):
            parts = entry.strip().split(":")
            if len(parts) >= 3 and parts[0] in ("http-get", "*"):
                types.append(parts[2].strip())
        return types or None

    def play(self) -> None:
        self._transport("Play", Speed=1)

    def pause(self) -> None:
        self._transport("Pause")

    def stop(self) -> None:
        self._transport("Stop")

    def seek(self, seconds: float) -> None:
        self._transport("Seek", Unit="REL_TIME", Target=format_time(seconds))

    def get_state(self) -> str:
        """PLAYING, PAUSED_PLAYBACK, STOPPED, TRANSITIONING or NO_MEDIA_PRESENT, or
        TAKEN_OVER when another app gave the device something else to play"""
        state = self._transport("GetTransportInfo").get("CurrentTransportState", "")
        if not (self._loaded_url and self._track_uri):
            return state
        if html.unescape(self._track_uri) in self._sent_urls:
            self._seen_ours = True
        elif state in ("PLAYING", "PAUSED_PLAYBACK", "TRANSITIONING") and (
            # Right after a load, Kodi still reports the track it had before
            # (from another app, or another run of this one) for a moment
            self._seen_ours or time.monotonic() - self._loaded_at > LOAD_GRACE
        ):
            return "TAKEN_OVER"
        return state

    def plays_ours(self) -> bool:
        """Whether the track the device last reported is one this app sent: right
        after a load, Kodi still reports the one it had before for a moment"""
        return not self._track_uri or html.unescape(self._track_uri) in self._sent_urls

    def seek_when_playing(self, seconds: float, timeout: float = 10) -> None:
        """Seek once playback has started, devices ignore a seek before that.

        Some say they're playing before the track has started, so wait until they
        know its duration, and seek again if the position didn't move.
        """
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.get_state() == "PLAYING" and self.get_position()[1] > 0:
                break
            time.sleep(0.25)
        for _attempt in range(3):
            self.seek(seconds)
            time.sleep(1)
            if self.get_position()[0] >= seconds - 1:
                return
        logger.warning(f"The DLNA device didn't seek to {seconds:.0f} s")

    def get_position(self) -> tuple[float, float]:
        """Position and duration of the current track in seconds"""
        info = self._transport("GetPositionInfo")
        self._track_uri = info.get("TrackURI") or None
        return parse_time(info.get("RelTime")), parse_time(info.get("TrackDuration"))

    def volume_range(self) -> tuple[int, int]:
        """The lowest and highest volume the device takes: most go from 0 to 100,
        some to 30 or 60, and those got 0 to 100 sent as if they all did"""
        if self._volume_range is None:
            self._volume_range = (0, 100)
            if self.rendering_control_scpd:
                try:
                    self._volume_range = read_volume_range(self.rendering_control_scpd)
                except Exception as e:
                    logger.info(f"Couldn't read the volume range of {self.name}: {e}")
            if self._volume_range != (0, 100):
                logger.info(f"{self.name} takes a volume from {self._volume_range[0]} to {self._volume_range[1]}")
        return self._volume_range

    def get_volume(self) -> int | None:
        """The device's volume from 0 to 100, None if it has none"""
        if not self.rendering_control_url:
            return None
        reply = self._call(
            self.rendering_control_url,
            f"{RENDERING_CONTROL}:1",
            "GetVolume",
            {"InstanceID": 0, "Channel": "Master"},
        )
        try:
            volume = int(reply.get("CurrentVolume", ""))
        except ValueError:
            return None
        low, high = self.volume_range()
        return max(0, min(100, round((volume - low) * 100 / (high - low))))

    def set_volume(self, volume: int) -> None:
        if not self.rendering_control_url:
            return
        low, high = self.volume_range()
        self._call(
            self.rendering_control_url,
            f"{RENDERING_CONTROL}:1",
            "SetVolume",
            {
                "InstanceID": 0,
                "Channel": "Master",
                "DesiredVolume": round(low + max(0, min(100, volume)) * (high - low) / 100),
            },
        )

    @classmethod
    def from_location(cls, location: str) -> "Renderer | None":
        """Read a device's description, None if it can't play media"""
        with urllib.request.urlopen(location, timeout=TIMEOUT) as response:
            root = ET.fromstring(response.read())
        base = root.findtext(f"{DEVICE_NS}URLBase") or location
        for device in root.iter(f"{DEVICE_NS}device"):
            if not (device.findtext(f"{DEVICE_NS}deviceType") or "").startswith(
                RENDERER_TYPE[:-1]
            ):
                continue
            urls = {}
            scpd = None
            for service in device.iter(f"{DEVICE_NS}service"):
                service_type = service.findtext(f"{DEVICE_NS}serviceType") or ""
                control = service.findtext(f"{DEVICE_NS}controlURL") or ""
                for name in (AV_TRANSPORT, RENDERING_CONTROL, CONNECTION_MANAGER):
                    if service_type.startswith(name) and name not in urls:
                        urls[name] = urllib.parse.urljoin(base, control)
                        if name == RENDERING_CONTROL:
                            description = service.findtext(f"{DEVICE_NS}SCPDURL")
                            if description:
                                scpd = urllib.parse.urljoin(base, description)
            if AV_TRANSPORT not in urls:
                continue
            return cls(
                udn=device.findtext(f"{DEVICE_NS}UDN") or location,
                name=device.findtext(f"{DEVICE_NS}friendlyName") or location,
                location=location,
                av_transport_url=urls[AV_TRANSPORT],
                rendering_control_url=urls.get(RENDERING_CONTROL),
                connection_manager_url=urls.get(CONNECTION_MANAGER),
                rendering_control_scpd=scpd,
            )
        return None


def read_volume_range(location: str) -> tuple[int, int]:
    """The volume range a device's volume control description gives, 0 to 100
    when it gives none that makes sense"""
    with urllib.request.urlopen(location, timeout=TIMEOUT) as response:
        return parse_volume_range(response.read())


def parse_volume_range(description: bytes) -> tuple[int, int]:
    root = ET.fromstring(description)
    for variable in root.iter(f"{SERVICE_NS}stateVariable"):
        if (variable.findtext(f"{SERVICE_NS}name") or "").strip() != "Volume":
            continue
        allowed = variable.find(f"{SERVICE_NS}allowedValueRange")
        if allowed is None:
            break
        try:
            low = int(allowed.findtext(f"{SERVICE_NS}minimum") or "")
            high = int(allowed.findtext(f"{SERVICE_NS}maximum") or "")
        except ValueError:
            break
        if 0 <= low < high:
            return low, high
        break
    return 0, 100


def local_addresses() -> list[str]:
    """This computer's IPv4 address on each of its networks, but the loopback"""
    import fcntl

    addresses = []
    try:
        names = [name for _index, name in socket.if_nameindex()]
    except OSError:
        return addresses
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for name in names:
            try:
                # SIOCGIFADDR: the network's address, if it has an IPv4 one
                packed = fcntl.ioctl(
                    sock.fileno(), 0x8915, struct.pack("256s", name.encode()[:15])
                )
            except OSError:
                continue
            address = socket.inet_ntoa(packed[20:24])
            if not address.startswith("127.") and address not in addresses:
                addresses.append(address)
    return addresses


def send_everywhere(sock: socket.socket, data: bytes, destination) -> None:
    """Send a search to a multicast address out of every network this computer is
    on. By default it only goes out where the default route leads, so with a VPN
    on, or Wi-Fi and a cable at once, the devices' network could get nothing.
    Raises OSError if it couldn't go out anywhere."""
    sent = False
    for address in local_addresses():
        try:
            sock.setsockopt(
                socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(address)
            )
            sock.sendto(data, destination)
            sent = True
        except OSError as e:
            logger.debug(f"Couldn't search from {address}: {e}")
    if not sent:
        sock.setsockopt(
            socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton("0.0.0.0")
        )
        sock.sendto(data, destination)


def search_sockets(port: int, group: str | None = None) -> list[socket.socket]:
    """Sockets to ask the network from: one on a random port, as usual, and one
    on a fixed port, unless another program holds it alone. A firewall can only
    be told to let in answers to a port it knows in advance."""
    sockets = [socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)]
    standard = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        # Shared with others listening there (the system's own mDNS service on 5353)
        standard.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        standard.bind(("", port))
        if group:
            # Answers to the group come in on every network: listen on each
            joined = False
            for address in local_addresses() or ["0.0.0.0"]:
                membership = socket.inet_aton(group) + socket.inet_aton(address)
                try:
                    standard.setsockopt(
                        socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership
                    )
                    joined = True
                except OSError as e:
                    logger.debug(f"Couldn't listen for {group} on {address}: {e}")
            if not joined:
                raise OSError(f"couldn't join {group}")
        sockets.append(standard)
    except OSError as e:
        logger.info(f"Not searching from port {port}: {e}")
        standard.close()
    return sockets


def receive(sockets: list[socket.socket], wait: float, size: int):
    """The next message on any of sockets, as (data, address), or None"""
    ready, _, _ = select.select(sockets, [], [], wait)
    for sock in ready:
        try:
            return sock.recvfrom(size)
        except OSError:
            continue
    return None


def discover(timeout: float = 5.0) -> list[Renderer]:
    """Find the devices on the local network that can play media. Devices may wait
    up to MX (2 s) before answering and sometimes miss a search, so it's sent three
    times a second apart, and answers to the last one can come after 4 s"""
    search = (
        "M-SEARCH * HTTP/1.1\r\n"
        f"HOST: {SSDP_ADDRESS[0]}:{SSDP_ADDRESS[1]}\r\n"
        'MAN: "ssdp:discover"\r\n'
        "MX: 2\r\n"
        f"ST: {RENDERER_TYPE}\r\n\r\n"
    ).encode()
    locations = set()
    # Not from 1900 itself: DLNA devices answer straight to the asker, and a media
    # server on this computer (Rygel, MiniDLNA) holding 1900 could get them instead
    sockets = search_sockets(PORT)
    try:
        for sock in sockets:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        end = time.monotonic() + timeout
        next_search = 0.0
        searches = 0
        while time.monotonic() < end:
            if searches < 3 and time.monotonic() >= next_search:
                searches += 1
                # Sent a few times, as UDP can get lost
                sent = False
                for sock in sockets:
                    try:
                        send_everywhere(sock, search, SSDP_ADDRESS)
                        sent = True
                    except OSError as e:
                        logger.warning(f"Couldn't search for DLNA devices: {e}")
                if not sent:
                    return []
                next_search = time.monotonic() + 1
            message = receive(sockets, 0.5, 8192)
            if message is None:
                continue
            match = re.search(rb"(?im)^location:\s*(\S+)", message[0])
            # Only answers: the port also gets other computers' searches
            if match and message[0].startswith(b"HTTP/"):
                locations.add(match.group(1).decode(errors="replace"))
    finally:
        for sock in sockets:
            sock.close()

    def describe(location):
        try:
            return Renderer.from_location(location)
        except Exception as e:
            logger.info(f"Couldn't read the DLNA device at {location}: {e}")
            return None

    renderers = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for renderer in pool.map(describe, sorted(locations)):
            if renderer:
                renderers.setdefault(renderer.udn, renderer)
    return sorted(renderers.values(), key=lambda r: r.name.lower())


def format_time(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 3600}:{seconds // 60 % 60:02}:{seconds % 60:02}"


def parse_time(text: str | None) -> float:
    if not text or text == "NOT_IMPLEMENTED":
        return 0.0
    try:
        parts = [float(part) for part in text.split(":")]
    except ValueError:
        return 0.0
    seconds = 0.0
    for part in parts:
        seconds = seconds * 60 + part
    return seconds


def local_address_for(host: str) -> str:
    """The address of this computer that the device at host can reach"""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((host, 1900))
        return sock.getsockname()[0]


def pick_format(types: list[str] | None) -> AudioFormat:
    """The best format among the content types a device listed"""
    if not types:
        return FLAC_COPY
    listed = {t.split(";")[0].strip().lower(): t.split(";")[0].strip() for t in types}
    if "*" in listed or "audio/*" in listed:
        return FLAC_COPY
    for audio_format, names in FALLBACKS:
        for name in names:
            if name in listed:
                rates = _listed_rates(types, names)
                encoder = audio_format.encoder
                if rates:
                    # Only the rates it named ("audio/wav;rate=48000"): audioresample
                    # picks the closest one and leaves a song alone already at one
                    choices = ",".join(str(r) for r in rates)
                    encoder = f"audioresample ! audio/x-raw,rate={{{choices}}} ! {encoder}"
                # The device's own spelling: strict ones compare it as text
                return AudioFormat(
                    audio_format.extension,
                    listed[name],
                    encoder,
                    rates,
                    copy=audio_format.extension == "flac",
                )
    return FLAC_COPY


def _listed_rates(types: list[str], names) -> tuple:
    """The sample rates a device named for any of these content types, e.g.
    "audio/wav;rate=48000;channels=2"; empty when it named none"""
    rates = set()
    for entry in types:
        base, *params = entry.split(";")
        if base.strip().lower() not in names:
            continue
        for param in params:
            key, _, value = param.partition("=")
            if key.strip().lower() == "rate" and value.strip().isdigit():
                rates.add(int(value.strip()))
    return tuple(sorted(rates))


def track_metadata(track, url: str, mime: str, cover_url: str | None = None) -> str:
    """DIDL-Lite description of a track, shown by devices with a screen"""

    def text(value):
        return html.escape(value or "", quote=False)

    artist = track.artist.name if getattr(track, "artist", None) else ""
    album = track.album.name if getattr(track, "album", None) else ""
    cover = f"<upnp:albumArtURI>{text(cover_url)}</upnp:albumArtURI>" if cover_url else ""
    return (
        '<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
        f'<item id="{track.id}" parentID="0" restricted="1">'
        f"<dc:title>{text(track.name)}</dc:title>"
        f"<dc:creator>{text(artist)}</dc:creator>"
        f"<upnp:artist>{text(artist)}</upnp:artist>"
        f"<upnp:album>{text(album)}</upnp:album>{cover}"
        "<upnp:class>object.item.audioItem.musicTrack</upnp:class>"
        f'<res protocolInfo="http-get:*:{mime}:*" '
        f'duration="{format_time(track.duration or 0)}.000">{text(url)}</res>'
        "</item></DIDL-Lite>"
    )


class MediaServer:
    """Serves the prepared files to the devices on the local network"""

    def __init__(self) -> None:
        self._files: dict[str, tuple[Path, str]] = {}
        self._lock = threading.Lock()
        # Album covers, served from the image cache and never deleted here
        self._covers: dict[Path, str] = {}
        # When each file was last fetched, by its key, see fetched_since
        self._fetched: dict[str, float] = {}
        files = self._files
        lock = self._lock
        fetched = self._fetched

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                logger.debug("DLNA server: " + format % args)

            def do_HEAD(self):
                self._send(head=True)

            def do_GET(self):
                self._send(head=False)

            def _send(self, head):
                key = self.path.lstrip("/").split("/")[0].split(".")[0]
                with lock:
                    entry = files.get(key)
                    if entry:
                        fetched[key] = time.monotonic()
                if not entry or not entry[0].exists():
                    self.send_error(404)
                    return
                path, mime = entry
                size = path.stat().st_size
                start, end = 0, size - 1
                match = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range", ""))
                if match and (match.group(1) or match.group(2)):
                    if match.group(1):
                        start = int(match.group(1))
                        if match.group(2):
                            end = min(int(match.group(2)), size - 1)
                    else:
                        start = max(0, size - int(match.group(2)))
                    if start > end:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                else:
                    self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(end - start + 1))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("transferMode.dlna.org", "Streaming")
                self.send_header(
                    "contentFeatures.dlna.org",
                    "DLNA.ORG_OP=01;DLNA.ORG_CI=0;"
                    "DLNA.ORG_FLAGS=01700000000000000000000000000000",
                )
                self.end_headers()
                if head:
                    return
                with open(path, "rb") as f:
                    f.seek(start)
                    left = end - start + 1
                    try:
                        while left > 0:
                            chunk = f.read(min(65536, left))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            left -= len(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        pass

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                # Devices drop connections all the time, e.g. when seeking
                logger.debug(f"DLNA server: connection from {client_address} ended")

        try:
            self._server = Server(("0.0.0.0", PORT), Handler)
        except OSError as e:
            # Taken (another program, a second High Tide): any free port instead
            logger.warning(f"Port {PORT} isn't free ({e}), using another one")
            self._server = Server(("0.0.0.0", 0), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        logger.info(f"DLNA media server on port {self.port}")

    def add(self, path: Path, mime: str, host: str, extension: str) -> str:
        """Serve a file, returns its address as seen from host"""
        key = secrets.token_hex(8)
        with self._lock:
            self._files[key] = (path, mime)
        return f"http://{local_address_for(host)}:{self.port}/{key}.{extension}"

    def fetched_since(self, url: str, since: float) -> bool:
        """Whether a device fetched the file at url since then (monotonic time),
        so it can reach this computer. By file, not by who asked: a device can
        fetch from another address than the one it's known by"""
        key = url.rsplit("/", 1)[-1].split(".")[0]
        with self._lock:
            return self._fetched.get(key, 0.0) >= since

    def add_cover(self, path: Path, host: str) -> str:
        """Serve an album cover, returns its address as seen from host"""
        with self._lock:
            key = self._covers.get(path)
            if key is None:
                key = secrets.token_hex(8)
                self._covers[path] = key
                self._files[key] = (path, "image/jpeg")
        return f"http://{local_address_for(host)}:{self.port}/{key}.jpg"

    def remove_all_but(self, paths: list[Path]) -> None:
        """Stop serving the other files and delete them (not the covers)"""
        with self._lock:
            covers = set(self._covers.values())
            for key, (path, _mime) in list(self._files.items()):
                if key not in covers and path not in paths:
                    del self._files[key]
                    try:
                        os.unlink(path)
                    except OSError:
                        pass


def remove_prepared(folder: Path, keep: list[Path]) -> None:
    """Delete the songs got ready in folder, but those in keep and those still
    being got ready (prepare's .tmp, and the manifest or plain copy it reads)"""
    keep = {Path(path) for path in keep}
    try:
        paths = list(folder.iterdir())
    except OSError:
        return
    for path in paths:
        if path in keep or path.suffix in (".tmp", ".mpd", ".m4a"):
            continue
        try:
            path.unlink()
        except OSError:
            pass


def file_details(path: Path) -> dict:
    """The sample rate, bit depth and bitrate of a prepared file, as the device
    gets it; empty when it can't be read"""
    import gi

    gi.require_version("GstPbutils", "1.0")
    from gi.repository import Gst, GstPbutils

    try:
        info = GstPbutils.Discoverer.new(5 * Gst.SECOND).discover_uri(path.as_uri())
        audio = info.get_audio_streams()[0]
    except Exception as e:
        logger.warning(f"Couldn't read the format of {path.name}: {e}")
        return {}
    return {
        "rate": audio.get_sample_rate(),
        "depth": audio.get_depth(),
        "bitrate": audio.get_bitrate() or audio.get_max_bitrate(),
    }


def copy_flac(source_uri: str, destination: Path) -> bool:
    """Take the FLAC audio out of a song file of the music cache as it is, without
    decoding and encoding it again (0.1 s instead of 1.5 s for a 7-minute song).
    False when the file holds something else (AAC), or it didn't work."""
    from gi.repository import Gst

    tmp = destination.with_suffix(".tmp")
    pipeline = Gst.Pipeline.new("dlna-copy")
    source = Gst.Element.make_from_uri(Gst.URIType.SRC, source_uri, None)
    demux = Gst.ElementFactory.make("qtdemux", None)
    parse = Gst.ElementFactory.make("flacparse", None)
    sink = Gst.ElementFactory.make("filesink", None)
    if not all((source, demux, parse, sink)):
        return False
    sink.set_property("location", str(tmp))
    for element in (source, demux, parse, sink):
        pipeline.add(element)
    source.link(demux)
    parse.link(sink)
    found = {}

    def on_pad_added(_demux, pad):
        caps = pad.get_current_caps() or pad.query_caps(None)
        if caps.to_string().startswith("audio/x-flac") and "pad" not in found:
            found["pad"] = pad.link(parse.get_static_pad("sink")) == Gst.PadLinkReturn.OK

    demux.connect("pad-added", on_pad_added)
    # Not FLAC: qtdemux finds no pad to link and the pipeline stops with an error
    demux.connect("no-more-pads", lambda *_: found.setdefault("pad", False))
    pipeline.set_state(Gst.State.PLAYING)
    try:
        message = pipeline.get_bus().timed_pop_filtered(
            60 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR
        )
    finally:
        pipeline.set_state(Gst.State.NULL)
    ok = bool(found.get("pad")) and message is not None and message.type == Gst.MessageType.EOS
    if ok and tmp.exists():
        with open(tmp, "rb") as f:
            ok = f.read(4) == b"fLaC"
    if ok:
        tmp.rename(destination)
        return True
    tmp.unlink(missing_ok=True)
    return False


class Cancelled(Exception):
    """Getting a track ready stopped: another one was asked for meanwhile"""


def prepare(
    source_uri: str,
    destination: Path,
    audio_format: AudioFormat = FLAC,
    cancelled=None,
) -> None:
    """Decode a track (a DASH manifest, stream address or file) into a file the
    device plays: FLAC, lossless and what nearly every DLNA device plays, unless
    the device said it doesn't (Renderer.audio_format). A FLAC song from the music
    cache going to a DLNA device as FLAC at any rate is copied out instead
    (copy_flac, AudioFormat.copy). cancelled: checked a few times a second; when
    it says so, the work stops (a song not in the cache is downloaded whole) and
    Cancelled is raised."""
    from gi.repository import Gst

    if (
        audio_format.copy
        and source_uri.startswith("file:")
        and audio_format.extension == "flac"
        and not audio_format.rates
        and copy_flac(source_uri, destination)
    ):
        return

    tmp = destination.with_suffix(".tmp")
    pipeline = Gst.Pipeline.new("dlna-prepare")
    decode = Gst.ElementFactory.make("uridecodebin", None)
    convert = Gst.ElementFactory.make("audioconvert", None)
    encode = Gst.parse_bin_from_description(audio_format.encoder, True)
    sink = Gst.ElementFactory.make("filesink", None)
    decode.set_property("uri", source_uri)
    sink.set_property("location", str(tmp))
    for element in (decode, convert, encode, sink):
        pipeline.add(element)
    convert.link(encode)
    encode.link(sink)

    def on_pad_added(_decode, pad):
        caps = pad.get_current_caps() or pad.query_caps(None)
        sink_pad = convert.get_static_pad("sink")
        if caps.to_string().startswith("audio/") and not sink_pad.is_linked():
            pad.link(sink_pad)

    decode.connect("pad-added", on_pad_added)
    pipeline.set_state(Gst.State.PLAYING)
    bus = pipeline.get_bus()
    end = time.monotonic() + 10 * 60
    stopped = False
    message = None
    try:
        while time.monotonic() < end:
            message = bus.timed_pop_filtered(
                200 * Gst.MSECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR
            )
            if message is not None:
                break
            if cancelled is not None and cancelled():
                stopped = True
                break
    finally:
        pipeline.set_state(Gst.State.NULL)
    if stopped:
        tmp.unlink(missing_ok=True)
        raise Cancelled(destination.name)
    if not message or message.type == Gst.MessageType.ERROR:
        tmp.unlink(missing_ok=True)
        error = message.parse_error()[0].message if message else "timed out"
        raise DlnaError(f"Couldn't prepare the track: {error}")
    tmp.rename(destination)
