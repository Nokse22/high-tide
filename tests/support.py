# Loads High Tide for the tests from where its package is installed
# (HIGH_TIDE_PACKAGE, by default the Flatpak's /app/share/high-tide), without a
# window, the network or the keyring of whoever runs them.
#
# Run inside the Flatpak, as the workflow does:
#   flatpak run --command=python3 io.github.nokse22.high-tide -m unittest discover -s tests -v

import json
import os
import sys
import tempfile

# Every keyring call goes to a throwaway file (libsecret's file backend, as in
# the Flatpak), set before libsecret is first used
KEYRING_FILE = os.path.join(tempfile.mkdtemp(prefix="high-tide-tests-"), "test.keyring")
os.environ["SECRET_BACKEND"] = "file"
os.environ["SECRET_FILE_TEST_PATH"] = KEYRING_FILE
os.environ["SECRET_FILE_TEST_PASSWORD"] = "test"

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Secret", "1")
from gi.repository import Gio  # noqa: E402

PACKAGE = os.environ.get("HIGH_TIDE_PACKAGE", "/app/share/high-tide")
sys.path.insert(0, PACKAGE)
# The app's widgets are built from its UI files, which come with the package
Gio.Resource.load(os.path.join(PACKAGE, "high-tide.gresource"))._register()

DATA = os.path.join(os.path.dirname(__file__), "data")


def sample(name: str) -> dict:
    """One of TIDAL's answers saved in tests/data"""
    with open(os.path.join(DATA, f"{name}.json")) as f:
        return json.load(f)
