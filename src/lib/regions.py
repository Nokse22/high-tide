# regions.py
#
# Copyright 2026 The High Tide Contributors
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Leaving songs of some release regions out of mixes, radio and autoplay.

A song's region is the country its ISRC (the code of the recording) was
registered in: the code's first two letters. It isn't always where the artist is
from, or the language they sing in: a label or distributor abroad registers its
songs in its own country. Songs written in another alphabet, and songs of genres
tied to a place (K-Pop, Schlager), can be left out too.
"""

import logging
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from gettext import gettext as _
from gettext import translation
from typing import Any

from tidalapi.mix import Mix, MixV2

logger = logging.getLogger(__name__)

# The countries ISRCs are given out for, from the list of the International ISRC
# Registration Authority (isrc.ifpi.org, "Valid Characters in the ISRC Prefix",
# October 2026), under the names iso-codes has translations of
COUNTRIES = {
    "AD": "Andorra",
    "AE": "United Arab Emirates",
    "AF": "Afghanistan",
    "AG": "Antigua and Barbuda",
    "AI": "Anguilla",
    "AL": "Albania",
    "AM": "Armenia",
    "AO": "Angola",
    "AR": "Argentina",
    "AT": "Austria",
    "AU": "Australia",
    "AW": "Aruba",
    "AZ": "Azerbaijan",
    "BA": "Bosnia and Herzegovina",
    "BB": "Barbados",
    "BD": "Bangladesh",
    "BE": "Belgium",
    "BF": "Burkina Faso",
    "BG": "Bulgaria",
    "BH": "Bahrain",
    "BI": "Burundi",
    "BJ": "Benin",
    "BM": "Bermuda",
    "BN": "Brunei Darussalam",
    "BO": "Bolivia",
    "BR": "Brazil",
    "BS": "Bahamas",
    "BT": "Bhutan",
    "BW": "Botswana",
    "BY": "Belarus",
    "BZ": "Belize",
    "CA": "Canada",
    "CD": "Congo, The Democratic Republic of the",
    "CF": "Central African Republic",
    "CG": "Congo",
    "CH": "Switzerland",
    "CI": "Côte d'Ivoire",
    "CL": "Chile",
    "CM": "Cameroon",
    "CN": "China",
    "CO": "Colombia",
    "CR": "Costa Rica",
    "CU": "Cuba",
    "CV": "Cabo Verde",
    "CW": "Curaçao",
    "CY": "Cyprus",
    "CZ": "Czechia",
    "DE": "Germany",
    "DJ": "Djibouti",
    "DK": "Denmark",
    "DM": "Dominica",
    "DO": "Dominican Republic",
    "DZ": "Algeria",
    "EC": "Ecuador",
    "EE": "Estonia",
    "EG": "Egypt",
    "ER": "Eritrea",
    "ES": "Spain",
    "ET": "Ethiopia",
    "FI": "Finland",
    "FJ": "Fiji",
    "FR": "France",
    "GA": "Gabon",
    "GB": "United Kingdom",
    "GD": "Grenada",
    "GE": "Georgia",
    "GG": "Guernsey",
    "GH": "Ghana",
    "GI": "Gibraltar",
    "GM": "Gambia",
    "GN": "Guinea",
    "GQ": "Equatorial Guinea",
    "GR": "Greece",
    "GT": "Guatemala",
    "GW": "Guinea-Bissau",
    "GY": "Guyana",
    "HK": "Hong Kong",
    "HN": "Honduras",
    "HR": "Croatia",
    "HT": "Haiti",
    "HU": "Hungary",
    "ID": "Indonesia",
    "IE": "Ireland",
    "IL": "Israel",
    "IM": "Isle of Man",
    "IN": "India",
    "IQ": "Iraq",
    "IR": "Iran",
    "IS": "Iceland",
    "IT": "Italy",
    "JE": "Jersey",
    "JM": "Jamaica",
    "JO": "Jordan",
    "JP": "Japan",
    "KE": "Kenya",
    "KG": "Kyrgyzstan",
    "KH": "Cambodia",
    "KM": "Comoros",
    "KN": "Saint Kitts and Nevis",
    "KR": "South Korea",
    "KW": "Kuwait",
    "KY": "Cayman Islands",
    "KZ": "Kazakhstan",
    "LA": "Laos",
    "LB": "Lebanon",
    "LC": "Saint Lucia",
    "LI": "Liechtenstein",
    "LK": "Sri Lanka",
    "LR": "Liberia",
    "LS": "Lesotho",
    "LT": "Lithuania",
    "LU": "Luxembourg",
    "LV": "Latvia",
    "MA": "Morocco",
    "MC": "Monaco",
    "MD": "Moldova",
    "ME": "Montenegro",
    "MF": "Saint Martin (French part)",
    "MG": "Madagascar",
    "MK": "North Macedonia",
    "ML": "Mali",
    "MM": "Myanmar",
    "MN": "Mongolia",
    "MO": "Macao",
    "MP": "Northern Mariana Islands",
    "MR": "Mauritania",
    "MS": "Montserrat",
    "MT": "Malta",
    "MU": "Mauritius",
    "MV": "Maldives",
    "MW": "Malawi",
    "MX": "Mexico",
    "MY": "Malaysia",
    "MZ": "Mozambique",
    "NA": "Namibia",
    "NE": "Niger",
    "NG": "Nigeria",
    "NI": "Nicaragua",
    "NL": "Netherlands",
    "NO": "Norway",
    "NP": "Nepal",
    "NZ": "New Zealand",
    "OM": "Oman",
    "PA": "Panama",
    "PE": "Peru",
    "PF": "French Polynesia",
    "PG": "Papua New Guinea",
    "PH": "Philippines",
    "PK": "Pakistan",
    "PL": "Poland",
    "PR": "Puerto Rico",
    "PS": "Palestine, State of",
    "PT": "Portugal",
    "PY": "Paraguay",
    "QA": "Qatar",
    "RO": "Romania",
    "RS": "Serbia",
    "RU": "Russian Federation",
    "RW": "Rwanda",
    "SA": "Saudi Arabia",
    "SB": "Solomon Islands",
    "SC": "Seychelles",
    "SD": "Sudan",
    "SE": "Sweden",
    "SG": "Singapore",
    "SI": "Slovenia",
    "SK": "Slovakia",
    "SL": "Sierra Leone",
    "SM": "San Marino",
    "SN": "Senegal",
    "SO": "Somalia",
    "SR": "Suriname",
    "SS": "South Sudan",
    "ST": "Sao Tome and Principe",
    "SV": "El Salvador",
    "SX": "Sint Maarten (Dutch part)",
    "SY": "Syria",
    "SZ": "Eswatini",
    "TD": "Chad",
    "TG": "Togo",
    "TH": "Thailand",
    "TL": "Timor-Leste",
    "TN": "Tunisia",
    "TO": "Tonga",
    "TR": "Türkiye",
    "TT": "Trinidad and Tobago",
    "TW": "Taiwan",
    "TZ": "Tanzania",
    "UA": "Ukraine",
    "UG": "Uganda",
    "US": "United States",
    "UY": "Uruguay",
    "UZ": "Uzbekistan",
    "VC": "Saint Vincent and the Grenadines",
    "VE": "Venezuela",
    "VG": "Virgin Islands, British",
    "VN": "Vietnam",
    "VU": "Vanuatu",
    "XK": "Kosovo",
    "YE": "Yemen",
    "ZA": "South Africa",
    "ZM": "Zambia",
    "ZW": "Zimbabwe",
}


def N_(text: str) -> str:
    """Marks a text for translation, which happens when it's shown"""
    return text


# What people call the countries with a formal name above
EVERYDAY_NAMES = {
    "BA": N_("Bosnia"),
    "BN": N_("Brunei"),
    "CD": N_("DR Congo"),
    "CI": N_("Ivory Coast"),
    "CV": N_("Cape Verde"),
    "MF": N_("Saint Martin"),
    "MO": N_("Macau"),
    "PS": N_("Palestine"),
    "RU": N_("Russia"),
    "SX": N_("Sint Maarten"),
    "TL": N_("East Timor"),
    "TR": N_("Turkey"),
    "VG": N_("British Virgin Islands"),
}

# The other codes of countries that have more than one, from the same list. Codes
# given out worldwide (CP, DG, QN, TC, VV, ZZ) and those of countries that are no
# more (CS, YU) say nothing about a region: their songs are never skipped for it
OTHER_CODES = {
    "BC": "BR",
    "BK": "BR",
    "BP": "BR",
    "BX": "BR",
    "QR": "BR",
    "CB": "CA",
    "FO": "DK",
    "GL": "DK",
    "FX": "FR",
    "GX": "GB",
    "UK": "GB",
    "KS": "KR",
    "QM": "US",
    "QT": "US",
    "QZ": "US",
    "ZB": "ZA",
}

# TIDAL's genres that belong to a place or a language, by their id. Plain ones
# like Pop would take away most songs
GENRES = {
    "93": N_("Asian"),
    "154": N_("K-Pop"),
    "788": N_("Trot"),
    "132": N_("J-Pop"),
    "408": N_("Japanese"),
    "376": N_("Anime"),
    "793": N_("Visual Kei"),
    "133": N_("C-Pop"),
    "134": N_("Mandopop"),
    "144": N_("Cantopop"),
    "245": N_("Chinese"),
    "783": N_("Taiwanese Pop"),
    "784": N_("Hong Kong Pop"),
    "421": N_("Pinoy Pop"),
    "449": N_("Malaysian Pop"),
    "292": N_("Indonesian"),
    "94": N_("South Asian"),
    "29": N_("Indian"),
    "166": N_("Indian Pop"),
    "79": N_("Bollywood"),
    "274": N_("Punjabi"),
    "118": N_("Tamil"),
    "299": N_("Pakistani"),
    "149": N_("Russian"),
    "308": N_("Russian Pop"),
    "196": N_("Eastern European"),
    "762": N_("Balkan"),
    "27": N_("Arabic"),
    "121": N_("Middle Eastern"),
    "801": N_("Turkish"),
    "202": N_("Maghreb"),
    "199": N_("Greek"),
    "41": N_("African"),
    "258": N_("Afrobeat"),
    "659": N_("Afro Fusion"),
    "13": N_("Latin"),
    "75": N_("Latin Pop"),
    "189": N_("Reggaeton"),
    "74": N_("Brazilian"),
    "135": N_("Sertanejo"),
    "90": N_("Regional Mexican"),
    "161": N_("Spanish"),
    "310": N_("Rock en Español"),
    "33": N_("French Pop"),
    "77": N_("German Pop"),
    "223": N_("German Rock"),
    "59": N_("Schlager"),
    "53": N_("Italian Pop"),
    "72": N_("Dutch Pop"),
    "261": N_("Nordic"),
    "177": N_("Celtic"),
}

ISRC = re.compile(r"[A-Z]{2}[A-Z0-9]{3}\d{7}")
# Each is at least one request to TIDAL
PLAYLISTS_COUNTED = 20
# The most songs TIDAL is asked for at once about genres, and asked about to count
# the user's songs by genre
GENRES_ASKED = 20
SONGS_COUNTED = 1000
# Their letters are used as decoration in Latin names (KoЯn, a lone Ω)
LOOKALIKES = {"GREEK", "CYRILLIC", "COPTIC"}

_skipped: set[str] = set()
_skip_alphabets = False
_skipped_genres: set[str] = set()
# The ISRC of each song asked for, by the song's id; None when TIDAL has none
_isrcs: dict[int, str | None] = {}
# The genre ids of each song asked for, by the song's id
_genres: dict[int, frozenset[str]] = {}


def set_skipped(
    countries: Iterable[str], alphabets: bool, genres: Iterable[str] = ()
) -> None:
    """Set which countries' songs to skip, whether to skip songs written in
    another alphabet than the Latin one, and which genres (by id) to skip."""

    global _skipped, _skip_alphabets, _skipped_genres
    _skipped = set(countries)
    _skip_alphabets = bool(alphabets)
    _skipped_genres = set(genres) & set(GENRES)


def is_on() -> bool:
    """Return whether any songs are to be skipped."""

    return bool(_skipped) or _skip_alphabets or bool(_skipped_genres)


def genre_names() -> dict[str, str]:
    """The genres that can be skipped, by their id, in the user's language."""

    return {genre: _(name) for genre, name in GENRES.items()}


def names() -> dict[str, str]:
    """The countries' everyday names by their code, in the user's language: from
    High Tide's translations or those of iso-codes (installed with GStreamer), or
    else in English."""

    official = translation("iso_3166-1", fallback=True).gettext
    result = {code: official(name) for code, name in COUNTRIES.items()}
    for code, name in EVERYDAY_NAMES.items():
        # A formal name in the user's language beats an everyday one in English
        if _(name) != name or result[code] == COUNTRIES[code]:
            result[code] = _(name)
    return result


def codes_of(country: str) -> list[str]:
    """The codes a country's ISRCs start with, its own first."""

    return [country] + [c for c, other in OTHER_CODES.items() if other == country]


def region_of(track: Any) -> str | None:
    """The country a song's ISRC was registered in, None when that isn't known."""

    return _country(getattr(track, "isrc", None))


def _country(isrc: str | None) -> str | None:
    isrc = (isrc or "").upper().replace("-", "").replace(" ", "")
    if not ISRC.fullmatch(isrc):
        return None
    code = OTHER_CODES.get(isrc[:2], isrc[:2])
    return code if code in COUNTRIES else None


def _alphabet(letter: str) -> str:
    return unicodedata.name(letter, "").split(" ")[0]


def in_other_alphabet(text: str | None) -> bool:
    """Return whether a text has words in another alphabet than the Latin one."""

    # NFKC: letters in another style or width become plain ones
    for word in re.findall(r"[^\W\d_]+", unicodedata.normalize("NFKC", text or "")):
        others = {_alphabet(c) for c in word} - {"LATIN", "MODIFIER"}
        if others - LOOKALIKES:
            return True
        if others and len(word) > 1 and not any(_alphabet(c) == "LATIN" for c in word):
            return True
    return False


def _texts(track: Any) -> list[str | None]:
    artists = getattr(track, "artists", None) or [getattr(track, "artist", None)]
    return [
        getattr(track, "name", None),
        getattr(track, "version", None),
        getattr(getattr(track, "album", None), "name", None),
        *(getattr(artist, "name", None) for artist in artists),
    ]


def is_skipped(track: Any) -> bool:
    """Return whether a song is to be left out of mixes, radio and autoplay."""

    if _skipped and region_of(track) in _skipped:
        return True
    if _skipped_genres and _genres.get(track.id, frozenset()) & _skipped_genres:
        return True
    return _skip_alphabets and any(in_other_alphabet(t) for t in _texts(track))


def _missing_isrc(track: Any) -> bool:
    return (
        bool(_skipped) and not getattr(track, "isrc", None) and track.id not in _isrcs
    )


def _missing_genres(track: Any) -> bool:
    return bool(_skipped_genres) and track.id not in _genres


def missing_details(tracks: Iterable[Any]) -> bool:
    """Return whether TIDAL is still to be asked where some songs are from or
    what their genres are."""

    return any(_missing_isrc(t) or _missing_genres(t) for t in tracks)


def fill_details(session: Any, mix_id: str, tracks: list[Any]) -> None:
    """Give the songs of a mix or radio their ISRC and genres, which TIDAL leaves
    out of the page High Tide gets them from. Waits for TIDAL when some aren't
    known yet; when it can't be asked, they stay unknown and aren't skipped."""

    if any(_missing_isrc(t) for t in tracks):
        try:
            _isrcs.update(_ask(session, f"mixes/{mix_id}/items"))
            for track in tracks:
                _isrcs.setdefault(track.id, None)
        except Exception:
            logger.exception(f"Couldn't get the ISRCs of mix {mix_id}")
    if _skipped:
        for track in tracks:
            if not getattr(track, "isrc", None):
                track.isrc = _isrcs.get(track.id)
    missing = [t.id for t in tracks if _missing_genres(t)]
    if missing:
        try:
            fetch_genres(session, missing)
        except Exception:
            logger.exception(f"Couldn't get the genres of mix {mix_id}")


def fetch_genres(session: Any, song_ids: list[int]) -> None:
    """Ask TIDAL for the genres of songs, a few at a time. A song TIDAL doesn't
    answer about has none."""

    for start in range(0, len(song_ids), GENRES_ASKED):
        asked = song_ids[start : start + GENRES_ASKED]
        found, _names = _ask_genres(session, asked)
        for song_id in asked:
            _genres[song_id] = frozenset(found.get(int(song_id), ()))


def _ask_genres(
    session: Any, song_ids: list[int]
) -> tuple[dict[int, list[str]], dict[str, str]]:
    """The genre ids of songs by the songs' ids, and TIDAL's names of the genres"""

    answer = session.request.request(
        "GET",
        "tracks",
        params={
            "filter[id]": ",".join(str(i) for i in song_ids),
            "include": "genres",
            "countryCode": session.country_code,
        },
        base_url="https://openapi.tidal.com/v2/",
    ).json()
    found = {}
    for song in answer.get("data") or []:
        genres = (song.get("relationships") or {}).get("genres") or {}
        found[int(song["id"])] = [str(g["id"]) for g in genres.get("data") or []]
    names = {
        str(item["id"]): (item.get("attributes") or {}).get("genreName")
        for item in answer.get("included") or []
        if item.get("type") == "genres"
    }
    return found, names


def songs_genres(session: Any, song_ids: list[int]) -> dict[int, list[str]]:
    """The names of the genres of songs, as TIDAL tags them: in the user's language if
    they're among those that can be skipped, else in English."""

    known = genre_names()
    genres = {}
    for start in range(0, len(song_ids), GENRES_ASKED):
        found, names = _ask_genres(session, song_ids[start : start + GENRES_ASKED])
        for song_id, ids in found.items():
            named = [known.get(g) or names.get(g) for g in ids]
            # "Unknown" is one of TIDAL's genres
            genres[song_id] = list(
                dict.fromkeys(g for g in named if g and g != "Unknown")
            )
    return genres


def _ask(session: Any, path: str) -> dict[int, str | None]:
    """The ISRCs of the songs in a list of TIDAL's, by the songs' ids"""

    found: dict[int, str | None] = {}
    offset = 0
    while True:
        answer = session.request.request(
            "GET", path, params={"limit": 100, "offset": offset}
        ).json()
        items = answer.get("items") or []
        for entry in items:
            song = entry.get("item") or entry
            found[song["id"]] = song.get("isrc")
        offset += len(items)
        if not items or offset >= answer.get("totalNumberOfItems", 0):
            return found


def own_songs(
    session: Any, saved: Iterable[Any], playlists: Iterable[Any]
) -> dict[str, int]:
    """The user's songs: those in the listening history TIDAL shows on Home (the
    most played ones of all time, of the year and of the last months), the saved
    ones and those in their newest playlists. One id for each ISRC: a song on a
    single and on an album is one song. Waits for TIDAL, and fails when Home can't
    be loaded."""

    songs = {}
    for song in saved:
        if getattr(song, "isrc", None):
            songs.setdefault(song.isrc, song.id)
    lists = [f"mixes/{mix.id}/items" for mix in _listening_history(session)]
    lists += [f"playlists/{p.id}/items" for p in list(playlists)[:PLAYLISTS_COUNTED]]
    for path in lists:
        try:
            for song_id, isrc in _ask(session, path).items():
                if isrc:
                    songs.setdefault(isrc, song_id)
        except Exception:
            logger.exception(f"Couldn't count the songs of {path}")
    return songs


def count_countries(songs: dict[str, int]) -> dict[str, int]:
    """How many of some songs (by ISRC) come from each country"""

    countries = (_country(isrc) for isrc in songs)
    return dict(Counter(country for country in countries if country))


def count_genres(session: Any, songs: dict[str, int]) -> dict[str, int]:
    """How many of some songs (by ISRC) are of each genre that can be skipped.
    Waits for TIDAL; asks about at most SONGS_COUNTED songs."""

    song_ids = list(songs.values())[:SONGS_COUNTED]
    fetch_genres(session, [i for i in song_ids if i not in _genres])
    return dict(
        Counter(
            genre
            for i in song_ids
            for genre in _genres.get(i, frozenset())
            if genre in GENRES
        )
    )


def _listening_history(session: Any) -> list[Any]:
    for row in session.home().categories:
        more = getattr(row, "_more", None)
        # Its title is in the language of the account
        if "HISTORY_MIXES" in (getattr(more, "api_path", None) or ""):
            return [item for item in row.items if isinstance(item, (Mix, MixV2))]
    return []
