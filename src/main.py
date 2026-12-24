# main.py
#
# Copyright 2023 Nokse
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

import gc
import sys
import threading
from gettext import gettext as _
from pathlib import Path
from typing import Any, Callable, List

import requests
from gi.repository import Adw, Gio, GLib, GObject, Gtk

from .lib import tidal_compat, utils
from .lib.listenbrainz import SETTINGS_URL as LISTENBRAINZ_SETTINGS_URL
from .lib.player_object import AudioSink
from .lib import jack
from .widgets import regions_page
from .window import HighTideWindow

# The "Convert Songs To" choices, in the order the preferences row lists them
OUTPUT_RATES = [0, 44100, 48000, 88200, 96000, 176400, 192000]
# The README's steps for letting the sound card follow each song's rate
SAMPLE_RATE_HELP_URL = (
    "https://github.com/Nokse22/high-tide#my-dac-doesnt-run-at-the-songs-sample-rate"
)


def _connection_error(service: str, error: Exception) -> str:
    """What to show when connecting to service failed"""
    if isinstance(error.__cause__, requests.RequestException):
        return _("{} can't be reached").format(service)
    return str(error)


class HighTideApplication(Adw.Application):
    """The main application singleton class.

    This class handles the main application lifecycle, manages global actions,
    preferences, and provides the entry point for the High Tide TIDAL music player.
    """

    def __init__(self) -> None:
        super().__init__(
            application_id="io.github.nokse22.high-tide",
            flags=Gio.ApplicationFlags.HANDLES_OPEN,
        )
        self.create_action("quit", lambda *_: self.quit(), ["<primary>q", "<primary>w"])
        self.create_action("about", self.on_about_action)
        self.create_action(
            "preferences", self.on_preferences_action, ["<primary>comma"]
        )
        self.create_action("log-in", self.on_login_action)
        self.create_action("log-out", self.on_logout_action)

        utils.init()
        utils.setup_logging()
        # Before anything reads TIDAL's answers
        tidal_compat.install()

        self.settings: Gio.Settings = Gio.Settings.new("io.github.nokse22.high-tide")

        self.preferences: Gtk.Window | None = None

        self.alsa_devices = utils.get_alsa_devices()

        self.connect("shutdown", self.on_shutdown)
        # Follow the system, or always light or dark (the main menu's switcher)
        self.connect("startup", lambda *_: utils.apply_color_scheme(self.settings))
        self.settings.connect("changed::color-scheme", utils.apply_color_scheme)

    def on_shutdown(self, *args) -> None:
        """Report the play in progress, stop the device playing and the downloads
        before the app closes"""
        win = self.props.active_window
        if win and hasattr(win, "save_pending_volume"):
            win.save_pending_volume()
        if win and getattr(win, "play_reporter", None):
            win.play_reporter.flush()
        if utils.player_object:
            utils.player_object.stop_device()
            utils.player_object.stop_caching()
        for window in self.get_windows():
            if getattr(window, "videoplayer", None) is not None:
                # Stopped while the graphics are still there: a moving cover still
                # decoding when they went away crashed on the way out
                window.videoplayer.clear()

    def do_open(self, files: List[Gio.File], n_files: int, hint: str) -> None:
        # Brings the window up too: it may be hidden (running in the background)
        # or behind other windows
        self.do_activate()

        uri: str = files[0].get_uri()
        if uri:
            if self.win.is_logged_in:
                utils.open_tidal_uri(uri)
            else:
                self.win.queued_uri = uri

    def on_login_action(self, *args) -> None:
        """Handle the login action by initiating a new login process."""
        self.win.new_login()

    def on_logout_action(self, *args) -> None:
        """Handle the logout action by logging out the current user."""
        self.win.logout()

    def do_activate(self) -> None:
        """Activate the application by creating and presenting the main window."""
        self.win: HighTideWindow | None = self.props.active_window
        if not self.win:
            self.win = HighTideWindow(application=self)

        self.win.present()

    def on_about_action(self, widget: Any, *args) -> None:
        """Display the about dialog with application information"""
        about = Adw.AboutDialog(
            application_name="High Tide",
            application_icon="io.github.nokse22.high-tide",
            developer_name="The High Tide Contributors",
            version="1.20.0",
            developers=[
                "Nokse https://github.com/Nokse22",
                "Nila The Dragon https://github.com/nilathedragon",
                "Dråfølin https://github.com/drafolin",
                "Plamper https://github.com/Plamper",
                "Petru Mare https://github.com/Petru101",
                "AleksandarN-BG https://github.com/AleksandarN-BG",
            ],
            copyright="© 2023-2025 Nokse",
            license_type="GTK_LICENSE_GPL_3_0",
            issue_url="https://github.com/Nokse22/high-tide/issues",
            website="https://github.com/Nokse22/high-tide",
        )

        about.set_support_url("https://matrix.to/#/%23high-tide:matrix.org")

        about.present(self.props.active_window)

    def on_preferences_action(self, *args) -> None:
        """Display the preferences window and bind settings to UI controls"""

        if not self.preferences:
            builder: Gtk.Builder = Gtk.Builder.new_from_resource(
                "/io/github/nokse22/high-tide/ui/preferences.ui"
            )

            builder.get_object("_quality_row").set_selected(
                self.settings.get_int("quality")
            )
            builder.get_object("_quality_row").connect(
                "notify::selected", self.on_quality_changed
            )

            builder.get_object("_sink_row").set_selected(
                self.settings.get_int("preferred-sink")
            )
            builder.get_object("_sink_row").connect(
                "notify::selected", self.on_sink_changed
            )

            self.settings.bind(
                "autoplay",
                builder.get_object("_autoplay_row"),
                "active",
                Gio.SettingsBindFlags.DEFAULT,
            )

            self.settings.bind(
                "play-only-clicked",
                builder.get_object("_play_only_clicked_row"),
                "active",
                Gio.SettingsBindFlags.DEFAULT,
            )

            self.settings.bind(
                "download-my-tracks",
                builder.get_object("_download_my_tracks_row"),
                "active",
                Gio.SettingsBindFlags.DEFAULT,
            )
            self.downloads_size_label = builder.get_object("_downloads_size_label")
            self._setup_music_folder_row(builder)
            self._setup_music_cache_rows(builder)
            if utils.downloads is not None:
                utils.downloads.connect(
                    "changed", lambda *_: self.update_downloads_size()
                )

            blur_row = builder.get_object("_background_blur_row")
            self.settings.bind(
                "background-blur", blur_row, "active", Gio.SettingsBindFlags.DEFAULT
            )
            # How see-through: only with the blur on. Each change restyles and
            # redraws the whole see-through window (~100 ms on an older CPU). The
            # window still follows the slider at once: seeing it right away, even
            # if it lags, beat waiting for the slider to rest (tried 50-150 ms).
            # Steps that arrive together are drawn once. The setting is saved
            # once the slider rests (saving each step is slow, see the volume
            # slider)
            see_through_row = builder.get_object("_see_through_row")
            blur_row.bind_property(
                "active", see_through_row, "sensitive",
                GObject.BindingFlags.SYNC_CREATE,
            )
            blur_everything_row = builder.get_object("_blur_everything_row")
            self.settings.bind(
                "blur-everything", blur_everything_row, "active",
                Gio.SettingsBindFlags.DEFAULT,
            )
            blur_row.bind_property(
                "active", blur_everything_row, "sensitive",
                GObject.BindingFlags.SYNC_CREATE,
            )
            see_through = builder.get_object("_see_through_scale")
            see_through.set_value(self.settings.get_double("background-see-through"))
            self._see_through_show = 0
            self._see_through_save = 0

            def show_see_through():
                self._see_through_show = 0
                self.win.set_see_through(see_through.get_value())
                return False

            def save_see_through():
                self._see_through_save = 0
                self.settings.set_double("background-see-through", see_through.get_value())
                return False

            def on_see_through(scale):
                for name, delay, callback in (
                    ("_see_through_show", 0, show_see_through),
                    ("_see_through_save", 500, save_see_through),
                ):
                    if getattr(self, name):
                        GLib.source_remove(getattr(self, name))
                    setattr(self, name, GLib.timeout_add(delay, callback))

            see_through.connect("value-changed", on_see_through)

            bg_row: Gtk.Widget = builder.get_object("_background_row")
            bg_row.set_active(self.settings.get_boolean("run-background"))
            self.settings.bind(
                "run-background", bg_row, "active", Gio.SettingsBindFlags.DEFAULT
            )

            rate_row = builder.get_object("_output_rate_row")
            rate = self.settings.get_int("output-rate")
            rate_row.set_selected(OUTPUT_RATES.index(rate) if rate in OUTPUT_RATES else 0)
            rate_row.connect("notify::selected", self.on_output_rate_changed)
            builder.get_object("_sample_rate_help_row").connect(
                "activated",
                lambda *_: Gio.AppInfo.launch_default_for_uri(SAMPLE_RATE_HELP_URL, None),
            )

            builder.get_object("_normalize_row").set_active(
                self.settings.get_boolean("normalize")
            )
            builder.get_object("_normalize_row").connect(
                "notify::active", self.on_normalize_changed
            )

            fade_row = builder.get_object("_fade_on_pause_row")
            fade_row.set_active(self.settings.get_boolean("fade-on-pause"))
            fade_row.connect(
                "notify::active",
                lambda row, *_: self.win.change_fade_on_pause(row.get_active()),
            )

            builder.get_object("_quadratic_volume_row").set_active(
                self.settings.get_boolean("quadratic-volume")
            )
            builder.get_object("_quadratic_volume_row").connect(
                "notify::active", self.on_quadratic_volume_changed
            )

            video_cover_row = builder.get_object("_video_cover_row")
            if self.win.videoplayer.available:
                video_cover_row.set_active(self.settings.get_boolean("video-covers"))
            else:
                video_cover_row.set_sensitive(False)
                video_cover_row.set_subtitle(
                    _("Needs GStreamer's GTK 4 plugin, which isn't installed")
                )
            builder.get_object("_video_cover_row").connect(
                "notify::active", self.on_video_covers_changed
            )

            builder.get_object("_discord_rpc_row").set_active(
                self.settings.get_boolean("discord-rpc")
            )
            builder.get_object("_discord_rpc_row").connect(
                "notify::active", self.on_discord_rpc_changed
            )

            self.settings.bind(
                "prefer-clean-versions",
                builder.get_object("_prefer_clean_row"),
                "active",
                Gio.SettingsBindFlags.DEFAULT,
            )

            self.settings.bind(
                "external-lyrics",
                builder.get_object("_external_lyrics_row"),
                "active",
                Gio.SettingsBindFlags.DEFAULT,
            )

            self.settings.bind(
                "hide-ai-music",
                builder.get_object("_hide_ai_row"),
                "active",
                Gio.SettingsBindFlags.DEFAULT,
            )

            regions_row = builder.get_object("_regions_row")

            def show_regions(*_args):
                regions_row.set_subtitle(regions_page.summary(self.settings))

            for key in ("skip-regions", "skip-other-alphabets", "skip-genres"):
                self.settings.connect(f"changed::{key}", show_regions)
            show_regions()
            regions_row.connect(
                "activated",
                lambda *_: self.preferences.push_subpage(
                    regions_page.HTRegionsPage(self.settings)
                ),
            )

            self.lastfm_status_row = builder.get_object("_lastfm_status_row")
            self.lastfm_connect_button = builder.get_object(
                "_lastfm_connect_button"
            )
            self.lastfm_disconnect_button = builder.get_object(
                "_lastfm_disconnect_button"
            )
            self.lastfm_connect_button.connect(
                "clicked", self.on_lastfm_connect_clicked
            )
            self.lastfm_disconnect_button.connect(
                "clicked", self.on_lastfm_disconnect_clicked
            )
            self.lastfm_auth_pending = False
            self.update_lastfm_preferences()

            self.listenbrainz_token_row = builder.get_object(
                "_listenbrainz_token_row"
            )
            self.listenbrainz_token_help_row = builder.get_object(
                "_listenbrainz_token_help_row"
            )
            self.listenbrainz_status_row = builder.get_object(
                "_listenbrainz_status_row"
            )
            self.listenbrainz_disconnect_button = builder.get_object(
                "_listenbrainz_disconnect_button"
            )
            self.listenbrainz_token_row.connect(
                "apply", self.on_listenbrainz_token_applied
            )
            self.listenbrainz_token_help_row.connect(
                "activated",
                lambda *_: Gio.AppInfo.launch_default_for_uri(
                    LISTENBRAINZ_SETTINGS_URL, None
                ),
            )
            self.listenbrainz_disconnect_button.connect(
                "clicked", self.on_listenbrainz_disconnect_clicked
            )
            self.update_listenbrainz_preferences()

            self.alsa_row = builder.get_object("_alsa_device_row")

            # Create a new label factory to just set max_width
            # Idk how to add the tickmark back
            factory = Gtk.SignalListItemFactory()

            def setup(factory, list_item):
                label = Gtk.Label(xalign=0)
                label.set_width_chars(1)
                list_item.set_child(label)

            def bind(factory, list_item):
                label = list_item.get_child()
                string_obj = list_item.get_item()
                label.set_text(string_obj.get_string())

            factory.connect("setup", setup)
            factory.connect("bind", bind)

            self.alsa_row.set_factory(factory)

            names = Gtk.StringList.new([d["name"] for d in self.alsa_devices])
            self.alsa_row.set_model(names)

            last_used_device = self.settings.get_string("alsa-device")

            selected_index = next(
                (
                    i
                    for i, d in enumerate(self.alsa_devices)
                    if d["hw_device"] == last_used_device
                ),
                0,
            )
            self.alsa_row.set_selected(selected_index)
            builder.get_object("_alsa_device_row").set_selected(selected_index)
            self.alsa_row.connect("notify::selected", self.on_alsa_device_changed)

            alsa_used = AudioSink.ALSA == self.settings.get_int("preferred-sink")
            self.alsa_row.set_sensitive(alsa_used)

            builder.get_object("_sink_row").connect(
                "notify::selected-item", self.deactive_alsa_device_row
            )

            self.builder_sink_row = builder.get_object("_sink_row")
            self._setup_jack_connect_row(builder.get_object("_jack_connect_row"), setup, bind)

            self.blocked_groups = [
                (builder.get_object("_blocked_artists_group"), "artists"),
                (builder.get_object("_blocked_tracks_group"), "tracks"),
                (builder.get_object("_blocked_videos_group"), "videos"),
            ]
            self.blocked_rows = []

            self.hidden_albums_group = builder.get_object("_hidden_albums_group")
            self.hidden_album_rows = []
            utils.hidden_albums.connect(
                "changed", lambda *_: self.update_hidden_album_rows()
            )

            self.preferences = builder.get_object("_preference_window")

        self.update_blocked_rows()
        self.update_music_folder_row()
        self.update_downloads_size()
        self.update_music_cache_size()
        self.update_hidden_album_rows()
        self.preferences.present(self.win)
        # Its contents are only there once it's shown
        utils.fix_theme_icons(self.preferences)

    def _setup_music_folder_row(self, builder) -> None:
        """The folder the songs are kept in: choose another, or go back"""
        self.music_folder_row = builder.get_object("_music_folder_row")
        self.music_folder_button = builder.get_object("_music_folder_button")
        self.music_folder_reset_button = builder.get_object("_music_folder_reset_button")
        folder = utils.song_folder

        def on_chosen(dialog, result):
            try:
                picked = dialog.select_folder_finish(result)
            except GLib.Error:
                return  # Closed without choosing
            if picked.get_path() is None:
                utils.send_toast(_("Couldn't move your songs to that folder"), 5)
                return
            folder.choose(Path(picked.get_path()))

        def on_clicked(_button):
            if folder.moving:
                folder.cancel()
                return
            dialog = Gtk.FileDialog(title=_("Choose a Folder for Your Songs"))
            dialog.select_folder(self.win, None, on_chosen)

        def on_changed(*_args):
            self.update_music_folder_row()
            if not folder.moving:
                self.update_music_cache_size()
                self.update_downloads_size()

        self.music_folder_button.connect("clicked", on_clicked)
        self.music_folder_reset_button.connect("clicked", lambda *_: folder.use_default())
        folder.connect("changed", on_changed)

    def update_music_folder_row(self) -> None:
        """Where the songs are kept, or how far moving them is"""
        folder = utils.song_folder
        if folder.moving:
            done, total = folder.progress
            text = (
                _("Moving your songs: {} of {}").format(done, total)
                if total
                else _("Moving your songs…")
            )
        elif folder.missing():
            text = _(
                "{} can't be reached. Connect its disk, or choose the folder again"
            ).format(folder.shown_path)
        elif folder.is_default:
            text = _("High Tide's own folder")
        else:
            text = folder.shown_path
        self.music_folder_row.set_subtitle(text)
        self.music_folder_button.set_label(_("Cancel") if folder.moving else _("Choose…"))
        self.music_folder_reset_button.set_visible(
            not folder.moving and not folder.is_default
        )

    def _setup_music_cache_rows(self, builder) -> None:
        """How much the played songs may take, the space they use, and Clear"""
        row = builder.get_object("_music_cache_row")
        choices = utils.MUSIC_CACHE_CHOICES
        row.set_model(
            Gtk.StringList.new(
                [_("Off") if gb == 0 else _("Up to {} GB").format(gb) for gb in choices]
            )
        )
        current = self.settings.get_int("music-cache-gb")
        # A value set by hand outside the choices: the nearest one
        row.set_selected(
            min(range(len(choices)), key=lambda i: abs(choices[i] - current))
        )
        self.music_cache_size_label = builder.get_object("_music_cache_size_label")
        self.music_cache_clear_button = builder.get_object("_music_cache_clear_button")

        def on_selected(row, _pspec):
            gb = choices[row.get_selected()]
            if gb != self.settings.get_int("music-cache-gb"):
                self.settings.set_int("music-cache-gb", gb)
                utils.MUSIC_CACHE_GB = gb
                self.update_music_cache_size(utils.trim_music_cache)

        row.connect("notify::selected", on_selected)
        self.music_cache_clear_button.connect(
            "clicked", lambda *_: self.update_music_cache_size(utils.clear_music_cache)
        )

    def update_music_cache_size(self, first=None) -> None:
        """How much disk space the played songs take, in Preferences, after doing
        first (removing some) if given"""
        label, button = self.music_cache_size_label, self.music_cache_clear_button
        button.set_sensitive(False)

        def measure():
            if first is not None:
                first()
            size = utils.music_cache_size()

            def show():
                label.set_label(GLib.format_size(size))
                button.set_sensitive(size > 0)
                return False

            GLib.idle_add(show)

        threading.Thread(target=measure, daemon=True).start()

    def update_downloads_size(self) -> None:
        """How much disk space the downloads take, in Preferences"""
        downloads = utils.downloads
        if downloads is None:
            return
        label = self.downloads_size_label

        def measure():
            size = downloads.size()
            GLib.idle_add(lambda: (label.set_label(GLib.format_size(size)), False)[1])

        threading.Thread(target=measure, daemon=True).start()

    def update_blocked_rows(self) -> None:
        """Fill the Blocked preferences page with the blocked items"""

        for group, row in self.blocked_rows:
            group.remove(row)
        self.blocked_rows = []

        for group, name in self.blocked_groups:
            items = getattr(utils, f"blocked_{name}")
            group.set_visible(len(items) > 0)

            for item in items:
                row = Adw.ActionRow(title=item.name, use_markup=False)

                artists = getattr(item, "artists", None)
                if artists:
                    row.set_subtitle(", ".join(artist.name for artist in artists))

                button = Gtk.Button(
                    label=_("Unblock"), valign=Gtk.Align.CENTER, css_classes=["flat"]
                )
                button.connect(
                    "clicked",
                    lambda _btn, item=item: utils.toggle_blocked(
                        item, lambda *_: self.update_blocked_rows()
                    ),
                )
                row.add_suffix(button)

                group.add(row)
                self.blocked_rows.append((group, row))

    def update_hidden_album_rows(self) -> None:
        """Fill the Hidden preferences page with the albums hidden from artist
        pages (#98)"""
        group = self.hidden_albums_group
        for row in self.hidden_album_rows:
            group.remove(row)
        self.hidden_album_rows = []

        entries = utils.hidden_albums.entries()
        group.set_visible(len(entries) > 0)
        for artist_id, album_id, album_name, artist_name in entries:
            row = Adw.ActionRow(title=album_name, subtitle=artist_name, use_markup=False)
            button = Gtk.Button(
                label=_("Show"), valign=Gtk.Align.CENTER, css_classes=["flat"]
            )
            button.connect(
                "clicked",
                lambda _btn, a=artist_id, b=album_id: utils.hidden_albums.show(a, b),
            )
            row.add_suffix(button)
            group.add(row)
            self.hidden_album_rows.append(row)

    def on_quality_changed(self, widget: Any, *args) -> None:
        self.win.select_quality(widget.get_selected())

    def on_sink_changed(self, widget: Any, *args) -> None:
        self.win.change_audio_sink(widget.get_selected())

    def on_alsa_device_changed(self, widget: Any, *args) -> None:
        index = widget.get_selected()
        device_string = self.alsa_devices[index]["hw_device"]
        self.win.change_alsa_device(device_string)

    def on_output_rate_changed(self, widget: Any, *args) -> None:
        self.win.change_output_rate(OUTPUT_RATES[widget.get_selected()])

    def on_normalize_changed(self, widget: Any, *args) -> None:
        self.win.change_normalization(widget.get_active())

    def on_quadratic_volume_changed(self, widget: Any, *args) -> None:
        self.win.change_quadratic_volume(widget.get_active())

    def on_video_covers_changed(self, widget: Any, *args) -> None:
        self.win.change_video_covers_enabled(widget.get_active())

    def on_discord_rpc_changed(self, widget: Any, *args) -> None:
        self.win.change_discord_rpc_enabled(widget.get_active())

    def update_lastfm_preferences(self, error: str | None = None) -> None:
        client = self.win.lastfm_client
        self.lastfm_connect_button.set_sensitive(True)
        self.lastfm_disconnect_button.set_visible(client.authenticated)
        self.lastfm_connect_button.set_visible(not client.authenticated)

        if error:
            self.lastfm_status_row.set_title(_("Connection failed"))
            self.lastfm_status_row.set_subtitle(error)
        elif client.authenticated:
            self.lastfm_status_row.set_title(
                _("Connected as {username}").format(username=client.username)
            )
            self.lastfm_status_row.set_subtitle(
                _("Now playing and completed listens will be sent to Last.fm.")
            )
        elif self.lastfm_auth_pending:
            self.lastfm_status_row.set_title(_("Waiting for authorization"))
            self.lastfm_status_row.set_subtitle(
                _("Authorize High Tide in your browser, then click Finish.")
            )
            self.lastfm_connect_button.set_label(_("Finish"))
        else:
            self.lastfm_status_row.set_title(_("Not connected"))
            self.lastfm_status_row.set_subtitle("")
            self.lastfm_connect_button.set_label(_("Connect"))

    def on_lastfm_connect_clicked(self, *_args) -> None:
        self.lastfm_connect_button.set_sensitive(False)
        if self.lastfm_auth_pending:
            target = self.th_finish_lastfm_authentication
            args = ()
        else:
            target = self.th_begin_lastfm_authentication
            args = ()
        threading.Thread(target=target, args=args, daemon=True).start()

    def th_begin_lastfm_authentication(self) -> None:
        try:
            auth_url = self.win.lastfm_client.begin_authentication()
        except Exception as exc:
            message = _connection_error("Last.fm", exc)
            GLib.idle_add(self.on_lastfm_authentication_failed, message)
            return
        GLib.idle_add(self.on_lastfm_authorization_ready, auth_url)

    def on_lastfm_authorization_ready(self, auth_url: str) -> None:
        self.lastfm_auth_pending = True
        self.update_lastfm_preferences()
        Gio.AppInfo.launch_default_for_uri(auth_url, None)

    def th_finish_lastfm_authentication(self) -> None:
        try:
            self.win.lastfm_client.finish_authentication()
        except Exception as exc:
            message = _connection_error("Last.fm", exc)
            GLib.idle_add(self.on_lastfm_authentication_failed, message)
            return
        GLib.idle_add(self.on_lastfm_authentication_finished)

    def on_lastfm_authentication_finished(self) -> None:
        self.lastfm_auth_pending = False
        self.win.lastfm_scrobbler.credentials_changed()
        self.update_lastfm_preferences()

    def on_lastfm_authentication_failed(self, message: str) -> None:
        self.update_lastfm_preferences(message)

    def on_lastfm_disconnect_clicked(self, *_args) -> None:
        self.win.lastfm_client.disconnect()
        self.lastfm_auth_pending = False
        self.win.lastfm_scrobbler.credentials_changed()
        self.update_lastfm_preferences()

    def update_listenbrainz_preferences(self, error: str | None = None) -> None:
        client = self.win.listenbrainz_client
        connected = client.authenticated
        self.listenbrainz_token_row.set_sensitive(True)
        self.listenbrainz_token_row.set_visible(not connected)
        self.listenbrainz_token_help_row.set_visible(not connected)
        self.listenbrainz_disconnect_button.set_visible(connected)
        self.listenbrainz_status_row.set_visible(connected or bool(error))

        if error:
            self.listenbrainz_status_row.set_title(_("Connection failed"))
            self.listenbrainz_status_row.set_subtitle(error)
        elif connected:
            self.listenbrainz_status_row.set_title(
                _("Connected as {username}").format(username=client.username)
            )
            self.listenbrainz_status_row.set_subtitle(
                _("Songs you listen to will be sent to ListenBrainz.")
            )

    def on_listenbrainz_token_applied(self, row) -> None:
        token = row.get_text()
        row.set_sensitive(False)

        def connect():
            try:
                self.win.listenbrainz_client.connect(token)
            except Exception as exc:
                message = _connection_error("ListenBrainz", exc)
                GLib.idle_add(self.on_listenbrainz_connect_failed, message)
                return
            GLib.idle_add(self.on_listenbrainz_connected)

        threading.Thread(target=connect, daemon=True).start()

    def on_listenbrainz_connected(self) -> None:
        self.listenbrainz_token_row.set_text("")
        self.win.listenbrainz_scrobbler.credentials_changed()
        self.update_listenbrainz_preferences()

    def on_listenbrainz_connect_failed(self, message: str) -> None:
        self.update_listenbrainz_preferences(message)

    def on_listenbrainz_disconnect_clicked(self, *_args) -> None:
        self.win.listenbrainz_client.disconnect()
        self.win.listenbrainz_scrobbler.credentials_changed()
        self.update_listenbrainz_preferences()

    def _setup_jack_connect_row(self, row, setup, bind) -> None:
        """Where the JACK output connects to: the sound card, nothing (a
        patchbay connects it) or one of the JACK clients, like a sink"""
        if jack.IN_FLATPAK:
            # Flatpak apps can't connect their own JACK ports
            self.jack_destinations = [jack.NOTHING]
            labels = [_("Nothing (Use a Patchbay)")]
            row.set_subtitle(_("Apps from Flathub can't connect themselves"))
        else:
            saved = self.settings.get_string("jack-connect")
            clients = jack.list_destinations()
            if saved not in (jack.SOUND_CARD, jack.NOTHING) and saved not in clients:
                clients.append(saved)
            self.jack_destinations = [jack.SOUND_CARD, jack.NOTHING] + clients
            labels = [_("Sound Card"), _("Nothing (Use a Patchbay)")] + clients

        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", setup)
        factory.connect("bind", bind)
        row.set_factory(factory)
        row.set_model(Gtk.StringList.new(labels))

        saved = self.settings.get_string("jack-connect")
        if saved in self.jack_destinations:
            row.set_selected(self.jack_destinations.index(saved))
        row.connect("notify::selected", self.on_jack_connect_changed)

        self.jack_row = row
        self._update_jack_row(self.settings.get_int("preferred-sink"))
        self.builder_sink_row.connect(
            "notify::selected",
            lambda r, *_: self._update_jack_row(r.get_selected()),
        )

    def _update_jack_row(self, sink: int) -> None:
        self.jack_row.set_sensitive(sink == AudioSink.JACK)

    def on_jack_connect_changed(self, widget: Any, *args) -> None:
        index = widget.get_selected()
        if 0 <= index < len(self.jack_destinations):
            self.win.change_jack_connect(self.jack_destinations[index])

    def deactive_alsa_device_row(self, widget: Any, *args) -> None:
        # The row keeps the chosen device: going back to the first one started the
        # output again on top of the change to the other sink, and forgot the choice
        self.alsa_row.set_sensitive(widget.get_selected() == AudioSink.ALSA)

    def create_action(
        self, name: str, callback: Callable, shortcuts: List[str] | None = None
    ) -> None:
        """Create a new application action with optional keyboard shortcuts.

        Args:
            name: The action name
            callback: The callback function to execute when action is triggered
            shortcuts: Optional list of keyboard shortcut strings
        """
        action: Gio.SimpleAction = Gio.SimpleAction.new(name, None)
        action.connect("activate", callback)
        self.add_action(action)
        if shortcuts:
            self.set_accels_for_action(f"app.{name}", shortcuts)


def _collect_garbage() -> bool:
    """Run Python's garbage collector when it is due, with its own thresholds."""
    count, threshold = gc.get_count(), gc.get_threshold()
    for generation in (2, 1, 0):
        if threshold[generation] and count[generation] > threshold[generation]:
            gc.collect(generation)
            break
    return True


def main(version: str) -> int:
    """The application's entry point."""
    # Python's garbage collector runs on whichever thread asks for memory when it
    # is due. On a worker thread it destroys the widgets it frees there, which GTK
    # can't take: the app aborted in gtk_image_definition_unref. So it only runs
    # from the main loop
    gc.disable()
    GLib.timeout_add(250, _collect_garbage)

    app: HighTideApplication = HighTideApplication()
    app.set_version(version)
    return app.run(sys.argv)
