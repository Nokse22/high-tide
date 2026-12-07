# secret_storage.py
#
# Copyright 2025 Nokse <nokse@posteo.com>
#
# This file is free software; you can redistribute it and/or modify it
# under the terms of the GNU Lesser General Public License as published by
# the Free Software Foundation; either version 3 of the License, or (at
# your option) any later version.
#
# This file is distributed in the hope that it will be useful, but WITHOUT
# ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or
# FITNESS FOR A PARTICULAR PURPOSE. See the GNU Lesser General Public
# License for more details.
#
# You should have received a copy of the GNU Lesser General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: LGPL-3.0-or-later

import json
from typing import Any, Dict, Tuple

import tidalapi
from gi.repository import Secret, Xdp

import logging
logger = logging.getLogger(__name__)


class SecretStore:
    def __init__(self, session: tidalapi.Session) -> None:
        super().__init__()

        logger.info("initializing secret store")

        self.version = "0.0"
        self.session: tidalapi.Session = session

        self.token_dictionary: Dict[str, str] = {}
        self.attributes: Dict[str, Secret.SchemaAttributeType] = {
            "version": Secret.SchemaAttributeType.STRING
        }

        self.schema = Secret.Schema.new(
            "io.github.nokse22.high-tide", Secret.SchemaFlags.NONE, self.attributes
        )

        self.key: str = "high-tide-login"
        # The login is saved with an attribute of its own. Without one, Flatpak's
        # keyring (a file, where lookups don't tell High Tide's entries apart)
        # handed back whichever entry came first, e.g. the music cache key, and a
        # clear removed every entry, the music cache key and Last.fm too
        self.login_attributes: Dict[str, str] = {"version": "1"}

        # Ensure the Login keyring is unlocked (https://github.com/Nokse22/high-tide/issues/97)
        # This is also only possible outside of a flatpak.
        if not Xdp.Portal.running_under_flatpak():
            service = Secret.Service.get_sync(Secret.ServiceFlags.NONE)
            if service:
                collection = Secret.Collection.for_alias_sync(
                    service, Secret.COLLECTION_DEFAULT, Secret.CollectionFlags.NONE
                )
                if collection and collection.get_locked():
                    logger.info("Collection is locked, attempting to unlock")
                    service.unlock_sync([collection])

        password = Secret.password_lookup_sync(
            self.schema, self.login_attributes, None
        )
        try:
            if password:
                self.token_dictionary = json.loads(password)
            else:
                self._move_old_login()
        except Exception:
            logger.exception("Failed to load secret store, resetting")

            self.token_dictionary = {}

    def _old_login(self) -> Dict[str, Any]:
        """The login as saved before it had an attribute of its own"""
        flags = Secret.SearchFlags.ALL | Secret.SearchFlags.UNLOCK
        flags |= Secret.SearchFlags.LOAD_SECRETS
        for item in Secret.password_search_sync(self.schema, {}, flags, None):
            if item.get_label() != self.key or "version" in item.get_attributes():
                continue
            secret = item.retrieve_secret_sync(None)
            text = secret.get_text() if secret else None
            try:
                tokens = json.loads(text) if text else None
            except ValueError:
                continue
            if isinstance(tokens, dict) and tokens.get("access-token"):
                return tokens
        return {}

    def _move_old_login(self) -> None:
        """Save a login saved the old way with its attribute, and empty the old
        entry (saving with the same attributes replaces just that entry)"""
        tokens = self._old_login()
        if not tokens:
            return
        self.token_dictionary = tokens
        try:
            self._store(json.dumps(tokens))
            self._empty_old_login()
        except Exception:
            # The login still works as it is: moving it is tried again next start
            logger.exception("Could not move the saved login to its own keyring entry")
            return
        logger.info("Moved the saved login to its own keyring entry")

    def _empty_old_login(self) -> None:
        Secret.password_store_sync(
            self.schema, {}, Secret.COLLECTION_DEFAULT, self.key, "", None
        )

    def _store(self, text: str) -> None:
        Secret.password_store_sync(
            self.schema,
            self.login_attributes,
            Secret.COLLECTION_DEFAULT,
            self.key,
            text,
            None,
        )

    def get(self) -> Tuple[str, str, str]:
        """Get the stored authentication tokens.

        Returns:
            tuple: A tuple containing (token_type, access_token, refresh_token)
        """
        return (
            self.token_dictionary["token-type"],
            self.token_dictionary["access-token"],
            self.token_dictionary["refresh-token"],
        )

    def clear(self) -> None:
        """Clear all stored authentication tokens from memory and keyring.

        Removes tokens from the internal dictionary and deletes them from
        the system keyring/secret storage.
        """
        self.token_dictionary.clear()

        Secret.password_clear_sync(self.schema, self.login_attributes, None)
        # A login saved the old way, which a clear can't pick out on its own
        if self._old_login():
            self._empty_old_login()

    def save(self, is_pkce: bool = False) -> None:
        """Save the current session tokens to secure storage.

        Stores the session's token_type, access_token, and refresh_token
        in the system keyring for persistent authentication.
        """
        token_type: str = self.session.token_type
        access_token: str = self.session.access_token
        refresh_token: str = self.session.refresh_token
        expiry_time: Any = self.session.expiry_time

        self.token_dictionary = {
            "token-type": token_type,
            "access-token": access_token,
            "refresh-token": refresh_token,
            "expiry-time": str(expiry_time),
            "is-pkce": is_pkce,
        }

        self._store(json.dumps(self.token_dictionary))
