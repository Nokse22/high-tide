# The saved login next to the other things High Tide keeps in the keyring (the
# music cache key, Last.fm), in a keyring like the Flatpak's: a file where
# lookups don't tell entries apart by schema. 1.15.0 read the music cache key as
# the login once the login had been saved again, and Log Out removed every entry.

import json
import os
import unittest
from types import SimpleNamespace

import support
from gi.repository import Secret

from high_tide.lib import secret_storage

D = Secret.COLLECTION_DEFAULT
LOGIN = Secret.Schema.new(
    "io.github.nokse22.high-tide",
    Secret.SchemaFlags.NONE,
    {"version": Secret.SchemaAttributeType.STRING},
)
MUSIC = Secret.Schema.new(
    "io.github.nokse22.high-tide.music-key",
    Secret.SchemaFlags.NONE,
    {"purpose": Secret.SchemaAttributeType.STRING},
)
LASTFM = Secret.Schema.new(
    "io.github.nokse22.high-tide.lastfm",
    Secret.SchemaFlags.NONE,
    {"service": Secret.SchemaAttributeType.STRING},
)
OLD_LOGIN = json.dumps(
    {
        "token-type": "Bearer",
        "access-token": "old-access",
        "refresh-token": "old-refresh",
        "expiry-time": "2026-01-01 00:00:00",
        "is-pkce": True,
    }
)


def session(access="new-access"):
    return SimpleNamespace(
        token_type="Bearer",
        access_token=access,
        refresh_token="refresh",
        expiry_time="2026-12-31 00:00:00",
    )


def music_key():
    return Secret.password_lookup_sync(MUSIC, {"purpose": "music-cache"}, None)


def lastfm():
    return Secret.password_lookup_sync(LASTFM, {"service": "lastfm"}, None)


class KeyringTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Only ever the throwaway file: stop here if libsecret isn't using it
        Secret.password_store_sync(MUSIC, {"purpose": "guard"}, D, "guard", "x", None)
        Secret.password_clear_sync(MUSIC, {"purpose": "guard"}, None)
        if not os.path.exists(support.KEYRING_FILE):
            raise RuntimeError("libsecret isn't using the test keyring file")

    def setUp(self):
        # An empty pattern matches every entry in a keyring file
        Secret.password_clear_sync(MUSIC, {}, None)

    def store_others(self):
        Secret.password_store_sync(
            MUSIC, {"purpose": "music-cache"}, D, "High Tide music cache key", "music-key", None
        )
        Secret.password_store_sync(
            LASTFM, {"service": "lastfm"}, D, "High Tide Last.fm account", "lastfm-session", None
        )

    def test_old_login_behind_the_music_key_is_found(self):
        self.store_others()
        # Saved after the music key, the old way (no attributes)
        Secret.password_store_sync(LOGIN, {}, D, "high-tide-login", OLD_LOGIN, None)
        store = secret_storage.SecretStore(session())
        self.assertEqual(store.token_dictionary.get("access-token"), "old-access")
        # Moved to its own entry: found again at the next start
        again = secret_storage.SecretStore(session())
        self.assertEqual(again.token_dictionary.get("access-token"), "old-access")

    def test_renewed_login_survives_a_restart(self):
        self.store_others()
        secret_storage.SecretStore(session("first")).save(is_pkce=True)
        # A renewal saves the login again, which puts it behind the other entries
        renewed = secret_storage.SecretStore(session("renewed"))
        renewed.save(is_pkce=True)
        restart = secret_storage.SecretStore(session())
        self.assertEqual(restart.token_dictionary.get("access-token"), "renewed")
        self.assertEqual(music_key(), "music-key")

    def test_log_out_removes_only_the_login(self):
        self.store_others()
        store = secret_storage.SecretStore(session())
        store.save()
        store.clear()
        self.assertEqual(secret_storage.SecretStore(session()).token_dictionary, {})
        self.assertEqual(music_key(), "music-key")
        self.assertEqual(lastfm(), "lastfm-session")

    def test_log_out_also_removes_an_old_login(self):
        self.store_others()
        Secret.password_store_sync(LOGIN, {}, D, "high-tide-login", OLD_LOGIN, None)
        secret_storage.SecretStore(session()).clear()
        self.assertEqual(secret_storage.SecretStore(session()).token_dictionary, {})
        self.assertEqual(music_key(), "music-key")

    def test_log_in_again_after_log_out(self):
        store = secret_storage.SecretStore(session())
        store.save()
        store.clear()
        secret_storage.SecretStore(session("next")).save()
        self.assertEqual(
            secret_storage.SecretStore(session()).token_dictionary.get("access-token"), "next"
        )

    def test_a_broken_old_login_counts_as_none(self):
        self.store_others()
        Secret.password_store_sync(LOGIN, {}, D, "high-tide-login", '{"a": 3}', None)
        self.assertEqual(secret_storage.SecretStore(session()).token_dictionary, {})

    def test_no_login_at_all(self):
        self.store_others()
        self.assertEqual(secret_storage.SecretStore(session()).token_dictionary, {})


if __name__ == "__main__":
    unittest.main()
