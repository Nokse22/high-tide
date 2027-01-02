# window.py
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

import html
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from gettext import gettext as _
from pathlib import Path
from typing import Callable

import requests
import tidalapi
from gi.repository import Adw, Gio, GLib, GObject, Gst, Gtk, Pango, Xdp, Gdk
from tidalapi.exceptions import TooManyRequests
from tidalapi.media import Quality
from tidalapi.mix import MixV2

from .lib import (HTCache, LastFmClient, LastFmScrobbler, LastFmSecretStore,
                  ListenBrainzClient, ListenBrainzScrobbler,
                  ListenBrainzSecretStore, PlayerObject, RepeatType, SecretStore,
                  ai, utils)
from .lib import cast, dlna, lyrics
from .lib.cover_video import CoverVideo
from .lib import answers, regions, scramble
from .lib.tidal_compat import AbuseDetected, TidalBackoffError
from .lib.downloads import DownloadManager
from .lib.music_folder import MusicFolder
from .lib.play_reporter import PlayReporter
from .lib.player_object import AudioSink, SavedSong
from .widgets.link_label_widget import show_full_names
from .widgets.track_menu import TrackMenu
from .login import LoginDialog
from .mpris import MPRIS
from .pages import (HTAlbumPage, HTArtistPage, HTCollectionPage, HTCreditsPage,
                    HTExplorePage, HTFromFunctionPage, HTGenericPage, HTMixPage,
                    HTNotLoggedInPage, HTPlaylistPage)
from .widgets import (HTGenericTrackWidget, HTLinkLabelWidget, HTLyricsWidget,
                      HTQueueWidget)

import logging
logger = logging.getLogger(__name__)

# Milliseconds a song must stay before its album's moving cover loads (#475)
VIDEO_COVER_WAIT = 1500

# Milliseconds the progress slider has to stay still before the song jumps there
SEEK_WAIT = 250

# from .new_playlist import NewPlaylistWindow

GObject.type_register(HTGenericTrackWidget)
GObject.type_register(HTLinkLabelWidget)
GObject.type_register(HTQueueWidget)
GObject.type_register(HTLyricsWidget)


@Gtk.Template(resource_path="/io/github/nokse22/high-tide/ui/window.ui")
class HighTideWindow(Adw.ApplicationWindow):
    __gtype_name__ = "HighTideWindow"

    progress_bar = Gtk.Template.Child()
    duration_label = Gtk.Template.Child()
    time_played_label = Gtk.Template.Child()
    shuffle_button = Gtk.Template.Child()
    navigation_view = Gtk.Template.Child()
    play_button = Gtk.Template.Child()
    small_progress_bar = Gtk.Template.Child()
    song_title_label = Gtk.Template.Child()
    miniplayer_title_label = Gtk.Template.Child()
    sidebar_title_label = Gtk.Template.Child()
    playing_track_picture = Gtk.Template.Child()
    cover_overlay = Gtk.Template.Child()
    cover_volume_revealer = Gtk.Template.Child()
    cover_volume_icon = Gtk.Template.Child()
    cover_volume_label = Gtk.Template.Child()
    playing_track_image = Gtk.Template.Child()
    sidebar_track_image = Gtk.Template.Child()
    artist_label = Gtk.Template.Child()
    miniplayer_artist_label = Gtk.Template.Child()
    volume_button = Gtk.Template.Child()
    output_button = Gtk.Template.Child()
    output_popover = Gtk.Template.Child()
    output_list = Gtk.Template.Child()
    output_empty_box = Gtk.Template.Child()
    output_searching_box = Gtk.Template.Child()
    in_my_collection_button = Gtk.Template.Child()
    explicit_label = Gtk.Template.Child()
    ai_label = Gtk.Template.Child()
    queue_widget = Gtk.Template.Child()
    lyrics_widget = Gtk.Template.Child()
    repeat_button = Gtk.Template.Child()
    home_button = Gtk.Template.Child()
    explore_button = Gtk.Template.Child()
    collection_button = Gtk.Template.Child()
    player_lyrics_queue = Gtk.Template.Child()
    navigation_buttons = Gtk.Template.Child()
    buffer_spinner = Gtk.Template.Child()
    quality_label = Gtk.Template.Child()
    toast_overlay = Gtk.Template.Child()
    playing_track_widget = Gtk.Template.Child()
    sidebar_stack = Gtk.Template.Child()
    multilayout_view = Gtk.Template.Child()
    player_split_view = Gtk.Template.Child()
    queue_split_view = Gtk.Template.Child()
    bottom_sheet = Gtk.Template.Child()
    queue_panel_box = Gtk.Template.Child()
    queue_tab_box = Gtk.Template.Child()
    queue_page = Gtk.Template.Child()
    queue_button = Gtk.Template.Child()
    go_next_button = Gtk.Template.Child()
    go_prev_button = Gtk.Template.Child()
    track_radio_button = Gtk.Template.Child()
    block_button = Gtk.Template.Child()
    block_menu = Gtk.Template.Child()
    more_button = Gtk.Template.Child()
    playing_from_button = Gtk.Template.Child()
    playing_from_icon = Gtk.Template.Child()
    playing_from_label = Gtk.Template.Child()

    secret_portal_dialog = Gtk.Template.Child()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # Own copies of icons the icon theme only has in colour (Oxygen)
        utils.fix_theme_icons(self)

        self.settings = Gio.Settings.new("io.github.nokse22.high-tide")
        utils.MUSIC_CACHE_GB = self.settings.get_int("music-cache-gb")
        self.settings.connect("changed::music-cache-gb", self._on_music_cache_gb_changed)
        # See-through, with the desktop blurring what's behind (see style.css)
        self.see_through_css = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(
            self.get_display(),
            self.see_through_css,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1,
        )
        self.set_see_through(self.settings.get_double("background-see-through"))
        self.settings.connect(
            "changed::background-see-through",
            lambda s, k: self.set_see_through(s.get_double(k)),
        )
        self.settings.connect("changed::background-blur", self._apply_background_blur)
        self.settings.connect("changed::blur-everything", self._apply_background_blur)
        self._apply_background_blur()
        # GTK can leave the tops of letters on screen when text changes (GTK issue
        # 8340). A background one shade off on every label and text field makes it
        # repaint each one's whole old and new area. Below the theme, so labels the
        # theme gives a background of their own keep it.
        self.repaint_text_css = Gtk.CssProvider()
        self.repaint_text_css.load_from_string(
            "label, text { background-color: rgb(0 0 0 / 0.4%); }"
        )
        Gtk.StyleContext.add_provider_for_display(
            self.get_display(),
            self.repaint_text_css,
            Gtk.STYLE_PROVIDER_PRIORITY_THEME - 100,
        )

        ai.set_hidden(self.settings.get_boolean("hide-ai-music"))
        self.settings.connect(
            "changed::hide-ai-music", self.on_hide_ai_music_changed
        )
        self._set_skipped_regions()
        for key in ("skip-regions", "skip-other-alphabets", "skip-genres"):
            self.settings.connect(f"changed::{key}", self.on_skipped_regions_changed)

        # Saved once a resize stops, not at every step of it: each save rewrites
        # the settings file, which can take a tenth of a second
        self.set_default_size(
            self.settings.get_int("window-width"),
            self.settings.get_int("window-height"),
        )
        self._window_size_timer: int | None = None
        self.connect("notify::default-width", self._on_window_resized)
        self.connect("notify::default-height", self._on_window_resized)
        self.connect("close-request", lambda *_: self.save_window_size() or False)
        # Quitting from the menu or with Ctrl+Q doesn't close the window first
        Gio.Application.get_default().connect(
            "shutdown", lambda *_: self.save_window_size()
        )
        self.settings.bind(
            "run-background", self, "hide-on-close", Gio.SettingsBindFlags.DEFAULT
        )

        self.create_action_with_target(
            "push-artist-page", GLib.VariantType.new("s"), self.on_push_artist_page
        )

        self.create_action_with_target(
            "push-album-page", GLib.VariantType.new("s"), self.on_push_album_page
        )

        self.create_action_with_target(
            "push-playlist-page", GLib.VariantType.new("s"), self.on_push_playlist_page
        )

        self.create_action_with_target(
            "push-folder-page", GLib.VariantType.new("s"), self.on_push_folder_page
        )

        self.create_action_with_target(
            "push-mix-page", GLib.VariantType.new("s"), self.on_push_mix_page
        )

        customize_home_action = Gio.SimpleAction.new("customize-home", None)
        customize_home_action.connect("activate", self.on_customize_home)
        self.add_action(customize_home_action)

        my_tracks_action = Gio.SimpleAction.new("push-my-tracks-page", None)
        my_tracks_action.connect("activate", self.on_push_my_tracks_page)
        self.add_action(my_tracks_action)

        self.create_action_with_target(
            "push-track-radio-page",
            GLib.VariantType.new("s"),
            self.on_push_track_radio_page,
        )

        self.create_action_with_target(
            "push-artist-radio-page",
            GLib.VariantType.new("s"),
            self.on_push_artist_radio_page,
        )

        self.create_action_with_target(
            "push-track-credits-page",
            GLib.VariantType.new("s"),
            self.on_push_track_credits_page,
        )

        self.create_action_with_target(
            "push-album-info-page",
            GLib.VariantType.new("s"),
            self.on_push_album_info_page,
        )
        
        self.create_action_with_target(
            "toggle-block-artist",
            GLib.VariantType.new("n"),
            self.on_toggle_block_playing_artist,
        )

        toggle_block_track_action = Gio.SimpleAction.new("toggle-block-track", None)
        toggle_block_track_action.connect("activate", self.on_toggle_block_playing_track)
        self.add_action(toggle_block_track_action)

        self.more_button.connect("notify::active", self._on_more_button_active)

        # The song the block menu was opened for
        self.block_menu_track = None
        self.block_button.connect("notify::active", self.on_block_button_active)
        # Block artist opens beside the menu on hover, like the song menu's
        self.block_button.get_popover().set_flags(Gtk.PopoverMenuFlags.NESTED)

        # self.create_action_with_target(
        #     'play-next',
        #     GLib.VariantType.new("s"),
        #     self.on_play_next)

        if self.settings.get_int("preferred-sink") not in list(AudioSink):
            # An output that isn't offered anymore
            self.settings.set_int("preferred-sink", AudioSink.AUTO)

        if self.settings.get_user_value("quadratic-volume") is None:
            # Quadratic volume became the default. For someone who never chose,
            # keep the loudness they're used to: the same level on the new curve
            # is the square root of the saved slider position.
            self.settings.set_boolean("quadratic-volume", True)
            self.settings.set_double("volume", self.settings.get_double("volume") ** 0.5)

        self.player_object = PlayerObject(
            self.settings.get_int("preferred-sink"),
            self.settings.get_string("alsa-device"),
            self.settings.get_boolean("normalize"),
            self.settings.get_boolean("quadratic-volume"),
            self.settings.get_int("output-rate"),
            self.settings.get_string("jack-connect"),
            self.settings.get_boolean("fade-on-pause"),
        )
        utils.player_object = self.player_object
        # Nothing while the slider is dragged: the lyrics show the place it's at
        self.lyrics_widget.position_func = lambda: (
            None
            if self._seek_timer
            else self.player_object.query_position(default=None)
        )

        utils.prefer_clean_versions = self.settings.get_boolean("prefer-clean-versions")
        self.settings.connect(
            "changed::prefer-clean-versions",
            lambda settings, key: setattr(
                utils, "prefer_clean_versions", settings.get_boolean(key)
            ),
        )
        self.player_object.set_discord_rpc(self.settings.get_boolean("discord-rpc"))
        self.lastfm_client = LastFmClient(LastFmSecretStore())
        self.lastfm_scrobbler = LastFmScrobbler(
            self.player_object, self.lastfm_client
        )
        self.listenbrainz_client = ListenBrainzClient(
            ListenBrainzSecretStore(), self.get_application().get_version() or ""
        )
        self.listenbrainz_scrobbler = ListenBrainzScrobbler(
            self.player_object, self.listenbrainz_client
        )

        if self.settings.get_user_value("volume") is None:
            # Saved in tenths by older versions
            volume = self.settings.get_int("last-volume") / 10
        else:
            volume = self.settings.get_double("volume")
        self._volume_from_player = False
        # See _save_volume
        self._volume_to_save: float | None = None
        self._volume_save_timer: int | None = None
        self.volume_button.get_adjustment().set_value(volume)
        self._setup_volume_button()
        self._set_volume_steps()
        self._setup_cover_scroll()
        self._setup_tab_shortcuts()
        self._setup_playback_shortcuts()
        # The slider shows the volume in use: this app's, or the device's while
        # playing on one; also when it's changed from elsewhere (media keys, the device)
        self.player_object.connect("volume-changed", self.on_player_volume_changed)
        self.player_object.bind_property(
            "volume-available",
            self.volume_button,
            "sensitive",
            GObject.BindingFlags.SYNC_CREATE,
        )

        self.player_object.connect("notify::shuffle", self.on_shuffle_changed)
        self.player_object.connect("update-slider", self.update_slider)
        self.player_object.connect("seeked", self.on_player_seeked)
        self.player_object.connect("song-changed", self.on_song_changed)
        self.player_object.connect("renderer-changed", self.on_renderer_changed)
        self.player_object.connect(
            "remote-format-changed", lambda *_: self._set_device_quality_tooltip()
        )
        self.player_object.connect(
            "stream-info-changed", lambda *_: self.set_quality_label()
        )
        pointer = Gtk.EventControllerMotion()
        pointer.connect("enter", self._on_quality_label_entered)
        self.quality_label.add_controller(pointer)
        self.player_object.connect("song-added-to-queue", self.on_song_added_to_queue)
        self.player_object.connect("next-songs-changed", self.on_next_songs_changed)
        self.player_object.connect("history-changed", self.on_history_changed)
        self.settings.bind(
            "autoplay", self.player_object, "autoplay", Gio.SettingsBindFlags.DEFAULT
        )
        self.settings.bind(
            "play-only-clicked",
            self.player_object,
            "only-clicked",
            Gio.SettingsBindFlags.DEFAULT,
        )
        self.player_object.connect("notify::playing", self.update_controls)
        self.player_object.connect(
            "notify::playing",
            lambda player, _: self.lyrics_widget.set_playing(player.playing),
        )
        # Lyrics from other sources, turned on or off: look the song up again
        self.settings.connect(
            "changed::external-lyrics", self.on_external_lyrics_changed
        )

        self.suspend_inhibit_cookie: int = 0
        self.player_object.connect(
            "notify::playing", lambda *_: self.update_suspend_inhibitor()
        )
        self.player_object.connect("buffering", self.on_song_buffering)
        self.player_object.connect("notify::repeat-type", self.update_repeat_button)
        self.player_object.connect(
            "notify::can-go-next",
            lambda *_: self.go_next_button.set_sensitive(
                self.player_object.can_go_next
            ),
        )
        self.player_object.connect(
            "notify::can-go-prev",
            lambda *_: self.go_prev_button.set_sensitive(
                self.player_object.can_go_prev
            ),
        )

        self.player_object.repeat_type = self.settings.get_int("repeat")

        self.artist_label.connect("activate-link", utils.open_uri)
        self.miniplayer_artist_label.connect("activate-link", utils.open_uri)
        self.title_labels = (
            self.song_title_label,
            self.miniplayer_title_label,
            self.sidebar_title_label,
        )
        for label in self.title_labels:
            label.connect("activate-link", utils.open_uri)
        show_full_names(*self.title_labels, self.miniplayer_artist_label)
        utils.before_page_opens = self._before_page_opens

        self.session = utils.create_tidal_session()
        # A key TIDAL renews is saved (_keep_renewed_login)
        renew = self.session.token_refresh

        def token_refresh(refresh_token):
            renewed = renew(refresh_token)
            if renewed:
                GLib.idle_add(self._keep_renewed_login)
            return renewed

        self.session.token_refresh = token_refresh
        # TIDAL's answers are kept, for when it can't be reached
        answers.install(self.session, Path(utils.CACHE_DIR, "answers"))

        utils.session = self.session
        utils.navigation_view = self.navigation_view
        utils.toast_overlay = self.toast_overlay
        utils.cache = HTCache(self.session)

        self.user = self.session.user

        self.play_reporter = PlayReporter(
            self.player_object,
            self.session,
            self.get_application().get_version() or "",
            Path(utils.CACHE_DIR, "plays-to-report.json"),
        )

        utils.song_folder = MusicFolder(
            self.player_object, self.settings, Path(utils.CACHE_DIR, "music")
        )
        self.downloads = DownloadManager(
            self.player_object, self.session, Path(utils.CACHE_DIR, "downloads.json")
        )
        utils.downloads = self.downloads
        self.settings.connect(
            "changed::download-my-tracks", self.downloads.on_my_tracks_setting
        )

        self.select_quality(self.settings.get_int("quality"))

        self.current_mix = None
        self.player_object.current_song_index = 0
        self.previous_fraction = 0
        # A place picked on the progress slider that the song hasn't jumped to yet
        self._seek_timer = 0
        release = Gtk.EventControllerLegacy()
        release.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        release.connect("event", self._on_progress_bar_event)
        self.progress_bar.add_controller(release)
        self.favourite_playlists = []
        self.my_playlists = []

        self.image_canc = None

        self.queued_uri = None
        self.is_logged_in = False
        # Logged in from what is kept, without reaching TIDAL (see th_login)
        self.offline_login = False
        self._login_retry = None

        self.videoplayer = CoverVideo()
        # The album whose moving cover the player holds
        self.video_cover_album = None
        # Waits before loading a new album's moving cover (_show_cover)
        self.video_cover_timer = 0

        self.video_covers_enabled = (
            self.settings.get_boolean("video-covers") and self.videoplayer.available
        )
        self.in_background = False
        # Whether the cover is on screen: not on the Lyrics and Queue tabs
        self.cover_on_screen = self.playing_track_picture.get_mapped()
        # Album whose moving cover waits until it can move (_video_cover_can_move)
        self.video_cover_pending = None

        self.queue_widget_updated = False
        # Saving the history waits until the saved one is back (th_restore_history)
        self.history_restored = False
        # Saving the queue waits until the saved one is back (th_set_last_playing_song)
        self.queue_restored = False

        # The queue is a panel on the right on desktop, a tab in the phone layout
        self.settings.bind(
            "queue-panel-open",
            self.queue_split_view,
            "show-sidebar",
            Gio.SettingsBindFlags.DEFAULT,
        )
        self.multilayout_view.connect("notify::layout-name", self._place_queue)
        self._place_queue()
        self._player_animation = None
        self.queue_split_view.connect("notify::show-sidebar", self._size_player, True)
        self.queue_split_view.connect("notify::collapsed", self._size_player)
        self._size_player()

        try:
            self.secret_store = SecretStore(self.session)
            threading.Thread(target=self.th_login, args=()).start()
        except Exception:
            self.secret_portal_dialog.present(self)
            return

        MPRIS(self.player_object, self)

        self.portal = Xdp.Portal()
        self.portal.set_background_status(_("Playing Music"))

        self.connect("notify::is-active", self.stop_video_in_background)
        self.playing_track_picture.connect("map", self._on_cover_on_screen, True)
        self.playing_track_picture.connect("unmap", self._on_cover_on_screen, False)
        self.player_object.connect("notify::playing", self._update_video_cover)
        self.connect("map", self._refresh_home)

        def tidy_cache():
            utils.trim_music_cache()
            # Album covers and moving covers: least recently used ones go above
            # 500 MB, apart from the covers of downloads (needed offline)
            utils.evict_cache(utils.IMG_DIR, 0.5, self.downloads.keeps_cover)
            # TIDAL's kept answers: 100 MB of the ones used last
            utils.evict_cache(Path(utils.CACHE_DIR, "answers"), 0.1, (answers.LOGIN,))
            scramble.scramble_cache(utils.MUSIC_DIR)
            utils.song_folder.resume()

        threading.Thread(target=tidy_cache, daemon=True).start()

    def _on_music_cache_gb_changed(self, settings, key) -> None:
        """How much the played songs may take was changed: anything over it goes now"""
        utils.MUSIC_CACHE_GB = settings.get_int(key)
        threading.Thread(target=utils.trim_music_cache, daemon=True).start()

    def set_see_through(self, amount: float) -> None:
        """How see-through the window is with "Blur behind the window" on,
        0.1 to 0.9. The window carries most of the colour; header bars and lists
        on top of it keep the same share of it. The side panels (player, queue)
        add none: with a layer of their own the player side let through much less
        than the pages and looked unblurred (18 % against 28 % by default). The
        line between them still sets them apart."""
        amount = min(max(amount, 0.1), 0.9)
        window = 1 - amount
        layer = window * 0.35 / 0.72
        colours = {
            "--window-bg-color": ("window_bg_color", window),
            "--sidebar-bg-color": ("sidebar_bg_color", 0),
            "--secondary-sidebar-bg-color": ("secondary_sidebar_bg_color", 0),
            # The theme's own colours for them while the window isn't focused
            "--sidebar-backdrop-color": ("sidebar_backdrop_color", 0),
            "--secondary-sidebar-backdrop-color": ("secondary_sidebar_backdrop_color", 0),
            "--headerbar-bg-color": ("headerbar_bg_color", layer),
            "--headerbar-backdrop-color": ("headerbar_backdrop_color", layer),
            "--view-bg-color": ("view_bg_color", layer),
        }
        # "Blur menus and dialogs too": dialogs are as see-through as the window,
        # and boxes (the settings' groups, the small player over the lyrics) take
        # the share header bars and lists take. Menus stay nearly solid, with only
        # a hint of the blur: where the desktop doesn't blur behind them, a menu
        # as see-through as the window showed what's behind it sharp
        everything = {
            "--popover-bg-color": ("popover_bg_color", max(window, 0.9)),
            "--dialog-bg-color": ("dialog_bg_color", window),
            "--card-bg-color": ("card_bg_color", layer),
        }

        def rule(selector, variables):
            lines = [
                f"  {variable}: alpha(@{named}, {alpha:.3f});"
                for variable, (named, alpha) in variables.items()
            ]
            return selector + " {\n" + "\n".join(lines) + "\n}\n"

        self.see_through_css.load_from_string(
            rule("window.background-blur", colours)
            + rule("window.background-blur.blur-everything", everything)
        )

    def _apply_background_blur(self, *args) -> None:
        if self.settings.get_boolean("background-blur"):
            self.add_css_class("background-blur")
        else:
            self.remove_css_class("background-blur")
        if self.settings.get_boolean("blur-everything"):
            self.add_css_class("blur-everything")
        else:
            self.remove_css_class("blur-everything")

    @Gtk.Template.Callback("copy_secret_service_override_command")
    def copy_secret_service_override_command (self, *args):
        clipboard = Gdk.Display().get_default().get_clipboard()
        clipboard.set("flatpak --user override --talk-name=org.freedesktop.secrets io.github.nokse22.high-tide")

    @Gtk.Template.Callback("secret_portal_dialog_response_cb")
    def secret_portal_dialog_response_cb(self, *args):
        self.get_application().quit()

    #
    #   LOGIN
    #

    def new_login(self):
        """Open a new login dialog for user authentication"""

        login_dialog = LoginDialog(self, self.session)
        login_dialog.present(self)

    def th_login(self):
        if not self.secret_store.token_dictionary:
            GLib.idle_add(self.on_login_failed)
            return

        # A browser login (PKCE) or a QR code one (TIDAL's device login), whose
        # songs come from another address (utils.get_stream)
        is_pkce = bool(self.secret_store.token_dictionary.get("is-pkce", False))
        utils.device_login = not is_pkce
        try:
            self.session.load_oauth_session(
                self.secret_store.token_dictionary["token-type"],
                self.secret_store.token_dictionary["access-token"],
                self.secret_store.token_dictionary["refresh-token"],
                self.secret_store.token_dictionary["expiry-time"],
                is_pkce=is_pkce,
            )
        except Exception as e:
            # TIDAL couldn't be reached or has trouble of its own, which says
            # nothing about the login: go on as who was logged in last time, with
            # what is kept, and ask again later
            no_answer = self._no_answer(e)
            if no_answer and answers.login_from_kept(self.session):
                logger.info(f"No answer from TIDAL ({e!r}): starting with what is kept")
                self.offline_login = True
                GLib.idle_add(self.on_logged_in)
            else:
                logger.exception("Error while logging in!")
                GLib.idle_add(self.on_login_failed)
            if no_answer:
                GLib.idle_add(self._retry_login_later)
        else:
            answers.keep_login(self.session)
            GLib.idle_add(self.on_logged_in)

    @staticmethod
    def _no_answer(error: Exception) -> bool:
        """Whether a failed login question says nothing about the login itself:
        TIDAL couldn't be reached, answered with an error of its own (500 and up),
        asked to slow down (python-tidal then holds back every question for a
        while), or what came back wasn't TIDAL's answer at all"""
        if isinstance(error, requests.HTTPError):
            response = error.response
            return response is not None and (
                response.status_code >= 500 or response.status_code == 429
            )
        return isinstance(
            error,
            (
                requests.ConnectionError,
                requests.Timeout,
                requests.exceptions.InvalidJSONError,
                TooManyRequests,
                TidalBackoffError,
                AbuseDetected,
            ),
        )

    def _keep_renewed_login(self) -> bool:
        """TIDAL gave the login a new key, the old one having run out (after four
        hours, with the browser login): save it. Otherwise the next start began
        with the old one again, was turned down and had to ask for a new one,
        three questions to TIDAL where one does."""
        store = getattr(self, "secret_store", None)
        tokens = store.token_dictionary if store else None
        key = self.session.access_token
        if tokens and key and key != tokens.get("access-token"):
            try:
                store.save(is_pkce=bool(tokens.get("is-pkce", False)))
            except Exception:
                logger.exception("Could not save the renewed login to the keyring")
        return False

    def _retry_login_later(self) -> bool:
        """Ask TIDAL about the login again every half minute until it answers"""
        if self._login_retry is None:
            self._login_retry = GLib.timeout_add_seconds(30, self._retry_login)
        return False

    def _retry_login(self) -> bool:
        def retry():
            tokens = self.secret_store.token_dictionary
            if not tokens:
                return
            try:
                self.session.load_oauth_session(
                    tokens["token-type"],
                    tokens["access-token"],
                    tokens["refresh-token"],
                    tokens["expiry-time"],
                    is_pkce=bool(tokens.get("is-pkce", False)),
                )
            except Exception as e:
                if self._no_answer(e):
                    GLib.idle_add(self._retry_login_later)
                    return
                logger.exception("Error while logging in!")
                if not self.is_logged_in:
                    GLib.idle_add(self.on_login_failed)
            else:
                if not self.secret_store.token_dictionary:
                    # Logged out while TIDAL was being asked
                    self._forget_login()
                    return
                answers.keep_login(self.session)
                GLib.idle_add(self._on_tidal_reached)

        self._login_retry = None
        threading.Thread(target=retry, daemon=True).start()
        return False

    def _on_tidal_reached(self) -> bool:
        """TIDAL answers again after a start without it"""
        logger.info("TIDAL can be reached again")
        self.offline_login = False
        if not self.is_logged_in:
            # Nothing was kept to start with
            self.on_logged_in()
            return False
        # The collection as it is now, the downloads, and Home if it is waiting
        utils.favourites_loaded.clear()
        threading.Thread(target=self.th_load_favourites, args=()).start()
        self.downloads.start()
        home = self.navigation_view.find_page("home")
        if home is not None and home.content_stack.get_visible_child_name() == "error":
            home._on_retry_clicked()
        return False

    def logout(self):
        """Log out the current user and return to login screen.

        Clears stored authentication tokens and navigates back to the
        not logged in page.
        """
        self.is_logged_in = False
        self.offline_login = False
        if self._login_retry is not None:
            GLib.source_remove(self._login_retry)
            self._login_retry = None

        # The music stops, and the player and the tabs wait for the next login
        self.player_object.pause()
        self.play_reporter.flush()
        self.player_lyrics_queue.set_sensitive(False)
        self.navigation_buttons.set_sensitive(False)
        # The next login brings the saved queue and history back: not on top of
        # these
        self.queue_restored = False
        self.history_restored = False
        self.player_object.clear_next_songs()
        del self.player_object.played_songs[:]
        self.player_object.can_go_prev = False
        self.player_object.notify("can-go-prev")
        self.player_object.emit("history-changed")

        # The login goes from the keyring and from High Tide itself: with it
        # still in the session, every page went on working as the account
        self.secret_store.clear()
        answers.forget()
        self.downloads.use_account(None)
        utils.device_login = False
        self._forget_login()
        utils.forget_account()

        page = HTNotLoggedInPage().load()
        self.navigation_view.replace([page])

    def _forget_login(self) -> None:
        self.session.access_token = None
        self.session.refresh_token = None
        self.session.expiry_time = None
        self.session.session_id = None

    def on_logged_in(self):
        """Handle successful user login"""
        logger.info("logged in")

        # The downloads of who logged in
        self.downloads.use_account(self.session.user.id)

        # Read before Home is shown, which counts as using Home
        last_tab = self.settings.get_string("last-tab")
        page = HTGenericPage.new_from_function(utils.session.home)
        page.hideable = True
        page.load()
        page.set_tag("home")
        self.navigation_view.replace([page])

        self.player_lyrics_queue.set_sensitive(True)
        self.navigation_buttons.set_sensitive(True)

        # The home page doesn't need the favourites, so they load next to it.
        # Pages that show hearts wait for them (waits_for_favourites).
        utils.favourites_loaded.clear()
        threading.Thread(target=self.th_load_favourites, args=()).start()
        threading.Thread(target=self.th_set_last_playing_song, args=()).start()
        threading.Thread(target=self.th_restore_history, args=()).start()
        threading.Thread(target=utils.get_blocked, args=()).start()
        self.downloads.start()

        self.is_logged_in = True

        # Open on the tab used last, with Home under it for Back (#148)
        # (the page gets its tag only once loaded, so the button is set here)
        if last_tab == "explore":
            self.navigation_view.push(HTExplorePage().load())
            self.explore_button.set_active(True)
        elif last_tab == "collection":
            # The favourites are loading already
            self.navigation_view.push(HTCollectionPage().load())
            self.collection_button.set_active(True)
        # Showing Home above saved "home"
        self.settings.set_string("last-tab", last_tab)

        if self.queued_uri:
            utils.open_tidal_uri(self.queued_uri)

    def on_login_failed(self):
        """Handle failed login attempts"""
        logger.error("login failed")

        page = HTNotLoggedInPage().load()
        self.navigation_view.replace([page])

    def th_load_favourites(self):
        utils.get_favourites()
        GLib.idle_add(self.update_in_my_collection_button)

    def update_in_my_collection_button(self):
        track = self.player_object.playing_track
        if track is None:
            return

        utils.set_in_my_collection_button(
            self.in_my_collection_button, utils.is_favourited(track)
        )

    def th_set_last_playing_song(self):
        index = self.settings.get_int("last-playing-index")
        thing_id = self.settings.get_string("last-playing-thing-id")
        thing_type = self.settings.get_string("last-playing-thing-type")
        track_id = self.settings.get_string("last-playing-track-id")

        logger.info(
            f"Last playing: {thing_id} of type {thing_type} index: {index} track: {track_id}"
        )

        tracks = None
        source = None

        try:
            if thing_type == "mix":
                source = self.session.mix(thing_id)
                tracks = utils.mix_tracks(source)
            elif thing_type == "album":
                source = self.session.album(thing_id)
                tracks = source.tracks()
            elif thing_type == "playlist":
                source = self.session.playlist(thing_id)
                tracks = source.tracks()
            elif thing_type == "artist":
                source = self.session.artist(thing_id)
                tracks = source.get_top_tracks()
            elif thing_type == "my-tracks":
                source = utils.MY_TRACKS
                utils.favourites_loaded.wait(15)
                tracks = list(utils.favourite_tracks)
            elif thing_type == "track":
                tracks = [self.session.track(thing_id)]
        except Exception:
            logger.exception("Error while setting last played song")

        alone = bool(thing_type) and self.settings.get_boolean("last-playing-alone")
        if alone and not any(str(t.id) == track_id for t in tracks or []):
            # No longer in what it was played from (a daily mix that changed): the
            # song itself, not another one
            try:
                tracks = [self.session.track(track_id)]
            except Exception:
                logger.exception("Couldn't get the last played song")
                tracks = None

        queue, queue_playing = self._fetch_saved_queue()

        def already_playing():
            # Something was played while last time's song was being fetched (a
            # tidal:// link the app was opened with, a click): it stays, and isn't
            # replaced by last time's song, paused, a moment later
            return self.player_object.list_request > 0

        if not tracks:
            def restore_queue_only():
                started = already_playing()
                # Something else started meanwhile replaced the queue
                if queue and not started:
                    self.player_object.restore_added(queue, queue_playing)
                self.queue_restored = True
                self.save_queue()
                if queue_playing and not started:
                    self.player_object.pause()
                return False

            GLib.idle_add(restore_queue_only)
            return

        # Find the song itself: the list may be in another order or have changed
        # (saved tracks), and older versions saved only the position
        for position, track in enumerate(tracks):
            if track_id and str(track.id) == track_id:
                index = position
                break
        index = min(max(index, 0), len(tracks) - 1)

        shuffle = self.settings.get_boolean("shuffle")
        shuffle_order = self.settings.get_strv("last-playing-shuffle-order")
        over = self.settings.get_boolean("last-playing-over")

        def restore():
            started = already_playing()
            player = self.player_object
            # Songs added while this was being fetched: kept, at the end
            early = [t for t in player.tracks_to_play if player.is_added(t)]
            # Shuffle first, so the other songs are the shuffled ones (#255)
            self.player_object.shuffle = shuffle
            if not started:
                # The source too, so the player shows what it's playing from
                if alone:
                    player.play_alone(tracks[index], source)
                else:
                    player.play_this(tracks, index, source=source)
                if shuffle:
                    self.player_object.restore_shuffled_order(shuffle_order)
            # The songs added to the queue go back where they were in it; one
            # that was playing plays again. Something else started meanwhile
            # replaced the queue
            if (queue or over) and not started:
                self.player_object.restore_added(queue, queue_playing, over)
            if early and not started:
                player.append_added(early)
            self.queue_restored = True
            self.save_queue()
            if not started:
                self.player_object.pause()
            return False

        GLib.idle_add(restore)

    #
    #   UPDATES UI
    #

    def on_song_changed(self, *args):
        """Handle song change events from the player.

        Updates the UI elements when the currently playing song changes,
        including album art, track information, and video covers.
        """
        logger.info("song changed")
        album = self.player_object.song_album
        track = self.player_object.playing_track

        if track is None:
            return

        track_name = track.full_name if hasattr(track, "full_name") else track.name
        # The title links to its album, like the artists to theirs
        if album:
            markup = f"<a href='album:{album.id}'>{html.escape(track_name)}</a>"
        else:
            markup = html.escape(track_name)
        for label in self.title_labels:
            label.set_markup(markup)
            label.set_tooltip_text(track_name)
        self.artist_label.set_artists(track.artists)
        self.explicit_label.set_visible(track.explicit)
        self.ai_label.set_visible(ai.is_ai(track))

        self.set_quality_label()

        self.track_radio_button.set_action_target_value(
            GLib.Variant("s", str(track.id))
        )
        self.block_button.set_sensitive(True)
        self._set_more_menu(track)
        self._update_playing_from()

        self.update_in_my_collection_button()

        self.save_last_playing_thing()

        if (
            self.video_covers_enabled
            and album.video_cover
            and not self.in_background
            and self.video_cover_album == album.id
            and self.playing_track_picture.get_paintable() is self.videoplayer.paintable
        ):
            # The same album: its moving cover keeps playing. Loading it again
            # for every song used up memory each time (#475)
            self.video_cover_pending = None
        else:
            self._show_cover(album)

        # Each its own: GTK doesn't announce an image's first file, so the small
        # card on the Lyrics and Queue tabs, bound to the other, missed the cover
        # of the first song after starting
        # A cover of an earlier song still downloading mustn't replace this one's
        if getattr(self, "small_image_canc", None):
            self.small_image_canc.cancel()
        self.small_image_canc = Gio.Cancellable.new()
        for image in (self.playing_track_image, self.sidebar_track_image):
            threading.Thread(
                target=utils.add_image, args=(image, album, self.small_image_canc)
            ).start()

        # The lyrics of the song before stayed until this song's were here: they
        # were marked along with this song, and a click on a line moved it there
        self.lyrics_widget.clear(loading=True)
        threading.Thread(target=self.th_add_lyrics_to_page, args=(track,)).start()

        self.control_bar_artist = track.artist
        self.update_slider(new_song=True)

        if self.queue_widget.get_mapped():
            self.queue_widget.update_all(self.player_object)
            self.queue_widget_updated = True
            self.queue_widget.follow_playing()
        else:
            self.queue_widget_updated = False

    def _cover_dimensions(self) -> int:
        """The size of cover to load for the player. The cover is small on a phone
        on its side: loaded that small it would be blurry once it's upright again"""
        return utils.get_best_dimensions(self.playing_track_picture, least=280)

    def _show_cover(self, album) -> None:
        """Show the album's cover in the player: moving if it has one and they're
        on and the window is in front, the still one otherwise"""
        if self.image_canc:
            self.image_canc.cancel()
        self.image_canc = Gio.Cancellable.new()

        if self.video_covers_enabled:
            self.videoplayer.pause()
            self.videoplayer.clear()
            self.video_cover_album = None

        dimensions = self._cover_dimensions()

        self.video_cover_pending = None
        if self.video_cover_timer:
            GLib.source_remove(self.video_cover_timer)
            self.video_cover_timer = 0
        if self.video_covers_enabled and album.video_cover and not self.in_background:
            # The still cover first; the moving one once the song stayed a moment.
            # Each moving cover GTK loads keeps some memory for good (#475): songs
            # only skipped past don't load theirs
            self.video_cover_timer = GLib.timeout_add(
                VIDEO_COVER_WAIT, self._load_video_cover_if_still_playing, album
            )
            threading.Thread(
                target=utils.add_picture,
                args=(self.playing_track_picture, album, dimensions, self.image_canc),
            ).start()
        else:
            if self.video_covers_enabled and album.video_cover:
                # Loading a video makes GTK decode it on the graphics card even
                # while paused, so the moving cover waits until the window is in
                # front again and the still cover is shown meanwhile
                self.video_cover_pending = album
            threading.Thread(
                target=utils.add_picture,
                args=(self.playing_track_picture, album, dimensions, self.image_canc),
            ).start()


    @staticmethod
    def _source_ref(source) -> tuple:
        """What a song was played from, as a type and id that can be fetched again
        after a restart, or ("", "") when it can't (search results, a single song)"""
        if source is utils.MY_TRACKS:
            return "my-tracks", ""
        if isinstance(source, (tidalapi.Album, tidalapi.Playlist, tidalapi.Mix,
                               MixV2, tidalapi.Artist)):
            kind = "mix" if isinstance(source, MixV2) else utils.get_type(source)
            return kind, str(source.id)
        return "", ""

    def _fetch_source(self, kind: str, thing_id: str):
        """Get what a song was played from again, from _source_ref's type and id"""
        if kind == "mix":
            return self.session.mix(thing_id)
        if kind == "album":
            return self.session.album(thing_id)
        if kind == "playlist":
            return self.session.playlist(thing_id)
        if kind == "artist":
            return self.session.artist(thing_id)
        if kind == "my-tracks":
            return utils.MY_TRACKS
        return None

    def save_queue(self) -> None:
        """Save the queue so the app can continue it after a restart.

        Saves what the list played is (an album, playlist, mix, artist or the saved
        tracks) and the song it's at; a song played on its own or from search
        results is saved alone. The rest of the list comes back from that. The
        songs that don't are saved one by one: the ones added by hand, and ones
        from before the list that Back went to.
        """
        if not self.queue_restored:
            # Saving now would drop the songs that are still being restored
            return
        player = self.player_object
        track, playing_other, over, songs = player.saved_songs()
        entries = []
        for position, song in enumerate(songs):
            current = "1" if playing_other and position == 0 else "0"
            kind, thing_id = self._source_ref(song.source)
            place = "" if song.place is None else song.place
            loop = "{}.{}".format(*song.loop) if song.loop else ""
            entries.append(
                f"{current}\t{song.track.id}\t{kind}\t{thing_id}\t{place}\t{loop}"
            )
        self.settings.set_strv("queue-songs", entries)

        if player.playing_track is None:
            return
        self.settings.set_boolean("last-playing-over", over)
        if track is None:
            # Only songs that were added
            self.settings.set_string("last-playing-thing-type", "")
            return

        thing_type, thing_id = self._source_ref(player.source_of(track))
        if not thing_type:
            # Can't be fetched again (search results, a single song): the song alone
            thing_type, thing_id = "track", str(track.id)

        self.settings.set_string("last-playing-thing-type", thing_type)
        self.settings.set_string("last-playing-thing-id", thing_id)
        self.settings.set_string("last-playing-track-id", str(track.id))
        # Played without the rest of its album: that doesn't come back either
        self.settings.set_boolean("last-playing-alone", player.is_alone(track))
        self.settings.set_int(
            "last-playing-index",
            player.id_list.index(track.id) if track.id in player.id_list else 0,
        )
        # The shuffled order too, so it continues the same after a restart (#255)
        others = {id(song.track) for song in songs} | {id(track)}
        order = [str(t.id) for t in player.tracks_to_play if id(t) not in others]
        if not player.shuffle:
            order = []
        self.settings.set_strv("last-playing-shuffle-order", order)

    def _fetch_saved_queue(self) -> tuple:
        """Get the songs save_queue saved one by one before the last restart, and
        whether the first one was playing"""
        try:
            saved = [e.split("\t") for e in self.settings.get_strv("queue-songs")]
            saved = [e for e in saved if len(e) in (4, 5, 6) and e[1]]
            # Older versions kept added songs apart, played before the rest: in
            # front of the queue, in their order
            saved = [e if len(e) > 4 else e + ["0"] for e in saved]
            if not saved:
                return [], False

            def get_track(entry):
                try:
                    return self.session.track(entry[1])
                except Exception:
                    logger.info(f"Song {entry[1]} of the queue can't be found")
                    return None

            def get_source(ref):
                try:
                    return self._fetch_source(*ref)
                except Exception:
                    logger.info(f"Can't get {ref} for the queue")
                    return None

            refs = {(kind, thing_id) for _, _, kind, thing_id, *_ in saved}
            with ThreadPoolExecutor(max_workers=8) as pool:
                tracks = list(pool.map(get_track, saved))
                sources = dict(zip(refs, pool.map(get_source, refs)))
            queue = []
            playing = False
            for track, entry in zip(tracks, saved):
                if track is None or utils.is_hidden_track(track):
                    continue
                current, _id, kind, thing_id, place, *loop = entry
                if current == "1" and not queue:
                    playing = True
                source = sources.get((kind, thing_id))
                place = int(place) if place else None
                if loop:
                    loop = tuple(int(n) for n in loop[0].split(".")) if loop[0] else None
                    queue.append(SavedSong(track, source, place, loop))
                else:
                    queue.append(SavedSong(track, source, place))
            logger.info(f"Queue restored: {len(queue)} songs, first playing: {playing}")
            return queue, playing
        except Exception:
            logger.exception("Error while restoring the queue")
            return [], False

    def save_history(self) -> None:
        """Save the played songs, with what each was played from, so the history
        is still there after a restart"""
        if not self.history_restored:
            # Saving now would drop the history that is still being restored
            return
        player = self.player_object
        entries = []
        for track in player.played_songs:
            source = track.__dict__.get("_ht_source")
            kind, thing_id = self._source_ref(source)
            entries.append(f"{track.id}\t{kind}\t{thing_id}")
        self.settings.set_strv("played-songs", entries)

    def th_restore_history(self) -> None:
        """Get the songs of the history saved before the last restart"""
        entries = []
        try:
            saved = [e.split("\t") for e in self.settings.get_strv("played-songs")]
            saved = [e for e in saved if len(e) == 3 and e[0]]

            def get_track(entry):
                try:
                    return self.session.track(entry[0])
                except Exception:
                    logger.info(f"Song {entry[0]} of the history can't be found")
                    return None

            def get_source(ref):
                try:
                    return self._fetch_source(*ref)
                except Exception:
                    logger.info(f"Can't get {ref} for the history")
                    return None

            refs = {(kind, thing_id) for _, kind, thing_id in saved}
            with ThreadPoolExecutor(max_workers=8) as pool:
                tracks = list(pool.map(get_track, saved))
                sources = dict(zip(refs, pool.map(get_source, refs)))
            entries = [
                (track, sources.get((kind, thing_id)))
                for track, (_, kind, thing_id) in zip(tracks, saved)
                if track is not None and not utils.is_hidden_track(track)
            ]
        except Exception:
            logger.exception("Error while restoring the history")

        def restore():
            logger.info(f"History restored: {len(entries)} songs")
            if entries:
                self.player_object.restore_history(entries)
            self.history_restored = True
            self.save_history()
            return False

        GLib.idle_add(restore)

    def on_history_changed(self, *args):
        if self.queue_widget.get_mapped():
            self.queue_widget.update_played_songs(self.player_object)
            # The restored history goes above Now Playing
            self.queue_widget.follow_playing()
        else:
            self.queue_widget_updated = False

    def save_last_playing_thing(self):
        """Save what's playing, the queue and the history, for after a restart"""
        self.save_history()
        self.save_queue()

    def _load_video_cover_if_still_playing(self, album) -> bool:
        self.video_cover_timer = 0
        playing = self.player_object.song_album
        if playing is None or playing.id != album.id:
            return False
        if not self._video_cover_can_move():
            # The window was left or the song paused meanwhile: it comes later
            self.video_cover_pending = playing
        else:
            # The still cover may still be loading: it mustn't replace the video
            self.image_canc.cancel()
            self.image_canc = Gio.Cancellable.new()
            self._load_video_cover(album)
        return False

    def _load_video_cover(self, album) -> None:
        self.video_cover_album = album.id
        threading.Thread(
            target=utils.add_video_cover,
            args=(
                self.playing_track_picture,
                self.videoplayer,
                album,
                self._cover_dimensions(),
                lambda: self._can_show_video_cover(album),
                self._update_video_cover,
                self.image_canc,
            ),
        ).start()

    def _can_show_video_cover(self, album) -> bool:
        """Whether a moving cover that just finished downloading can start. Not if
        the window was left or the song paused meanwhile: it's loaded once it can
        move again"""
        if not self._video_cover_can_move():
            self.video_cover_pending = album
            return False
        return True

    def stop_video_in_background(self, window, param):
        self.in_background = not self.is_active()
        self._update_video_cover()

    def _on_cover_on_screen(self, _picture, on_screen: bool) -> None:
        self.cover_on_screen = on_screen
        self._update_video_cover()

    def _video_cover_can_move(self) -> bool:
        """Moving covers take many times the processor time playing the music does,
        so they only move while they're seen and the music plays"""
        return (
            not self.in_background
            and self.cover_on_screen
            and self.player_object.playing
        )

    def _update_video_cover(self, *_args) -> None:
        """Let the moving cover move or stop it, or load the one that waits"""
        can_move = self._video_cover_can_move()
        album = self.player_object.song_album
        if self.video_cover_pending is not None and can_move:
            pending = self.video_cover_pending
            self.video_cover_pending = None
            if self.video_covers_enabled and pending is album:
                # The still cover may still be loading: it mustn't replace the video
                self.image_canc.cancel()
                self.image_canc = Gio.Cancellable.new()
                self._load_video_cover(album)
            return
        if not self.video_covers_enabled or not album or not album.video_cover:
            return

        if can_move:
            self.videoplayer.play()
        else:
            self.videoplayer.pause()

    def set_quality_label(self):
        """Update the quality label with current track's audio information.

        Displays information about the current track's codec, bit depth,
        sample rate, and audio quality in the UI.
        """
        codec = None
        bit_depth = None
        sample_rate = None

        stream = self.player_object.stream
        if not stream and not self.player_object.manifest:
            # Played from the music cache without TIDAL (e.g. offline)
            self.quality_label.set_visible(False)
            return
        if stream:
            if stream.bit_depth:
                bit_depth = f"{stream.bit_depth}-bit"
            if stream.sample_rate:
                sample_rate = f"{stream.sample_rate / 1000:.1f} kHz"
            if stream.audio_quality:
                match stream.audio_quality:
                    case "LOW":
                        bitrate = "96 kbps"
                    case "HIGH":
                        bitrate = "320 kbps"
                    case _:
                        bitrate = "Lossless"

        manifest = self.player_object.manifest
        if manifest:
            if manifest.codecs:
                codec = manifest.codecs
                if codec == "MP4A":
                    codec = "AAC"
                self.quality_label.set_visible(False)

        quality_text = f"{codec}"

        if bit_depth or sample_rate:
            quality_details = []
            if bit_depth and codec != "AAC":
                quality_details.append(bit_depth)
            if sample_rate and codec != "AAC":
                quality_details.append(sample_rate)
            if bitrate and codec == "AAC":
                quality_details.append(bitrate)

            if quality_details:
                quality_text += f" ({' / '.join(quality_details)})"

        self.quality_label.set_label(quality_text)
        self.quality_label.set_visible(True)
        self._set_device_quality_tooltip()

    def _set_device_quality_tooltip(self) -> None:
        """While playing on a device, the quality label's tooltip says what the
        device gets the song in, and why when it isn't what TIDAL sent"""
        self.quality_label.set_tooltip_text(self._device_quality_text())

    def _on_quality_label_entered(self, *_args) -> None:
        """On this computer the tooltip says when the song is converted. Asked each
        time, as another app can change it at any moment"""
        player = self.player_object
        if player.renderer:
            return
        self.quality_label.set_tooltip_text(None)
        track = player.playing_track

        def ask():
            GLib.idle_add(self._show_converted_to, track, player.converted_to())

        threading.Thread(target=ask, daemon=True).start()

    def _show_converted_to(self, track, rate: int | None) -> bool:
        player = self.player_object
        if rate and not player.renderer and player.playing_track is track:
            self.quality_label.set_tooltip_text(
                _(
                    "Your sound output is running at {}, so the song is converted to it"
                ).format(f"{rate / 1000:g} kHz")
            )
        return GLib.SOURCE_REMOVE

    def _device_quality_text(self) -> str | None:
        player = self.player_object
        renderer = player.renderer
        sent = player.remote_sent
        if not renderer or not sent or sent["track"] is not player.playing_track:
            return None
        audio_format = sent["format"]
        name = renderer.name
        kind = audio_format.extension.upper()

        def khz(rate):
            return f"{rate / 1000:g} kHz"

        if kind == "MP3":
            bitrate = sent.get("bitrate") or 320_000
            details = f"{round(bitrate / 1000)} kbps"
        else:
            parts = []
            if sent.get("depth"):
                parts.append(f"{sent['depth']}-bit")
            if sent.get("rate"):
                parts.append(khz(sent["rate"]))
            details = " / ".join(parts)
        sent_text = f"{kind} ({details})" if details else kind

        stream = player.stream
        source_rate = getattr(stream, "sample_rate", None)
        source_depth = getattr(stream, "bit_depth", None)
        manifest = player.manifest
        source_flac = (getattr(manifest, "codecs", "") or "").upper() == "FLAC"
        # Only the rates it listed, and the song isn't at one of them
        rates = audio_format.rates
        limited = bool(rates and source_rate and source_rate not in rates)
        numbers = [f"{r / 1000:g}" for r in rates]
        if len(numbers) > 1:
            numbers = [_("{} and {}").format(", ".join(numbers[:-1]), numbers[-1])]
        listed = f"{numbers[0]} kHz" if numbers else ""

        if kind == "MP3":
            return _("{} plays neither FLAC nor WAV, so it gets {}").format(name, sent_text)
        if kind == "WAV":
            if limited:
                return _(
                    "{} doesn't play FLAC and lists only {} for WAV, so it gets {}"
                ).format(name, listed, sent_text)
            return _("{} doesn't play FLAC, so it gets {}").format(name, sent_text)
        if limited and isinstance(renderer, cast.CastDevice):
            return _("Cast devices play up to 96 kHz, so {} gets {}").format(
                name, sent_text
            )
        if limited:
            return _("{} lists only {} for FLAC, so it gets {}").format(
                name, listed, sent_text
            )
        if (
            source_flac
            and sent.get("rate") == source_rate
            and (not source_depth or sent.get("depth") == source_depth)
        ):
            return _("{} gets the same {}").format(name, sent_text)
        return _("{} gets it as {}").format(name, sent_text)

    def update_controls(self, *args):
        """Update playback control button states based on player status"""
        if self.player_object.playing:
            self.play_button.set_icon_name("media-playback-pause-symbolic")
        else:
            self.play_button.set_icon_name("media-playback-start-symbolic")

    def update_suspend_inhibitor(self, *args):
        """Inhibit system suspend while a track is playing"""
        application = self.get_application()
        if not application:
            return

        if self.player_object.playing:
            if not self.suspend_inhibit_cookie:
                self.suspend_inhibit_cookie = application.inhibit(
                    self,
                    Gtk.ApplicationInhibitFlags.SUSPEND,
                    _("Playback of music is in progress"),
                )
                if self.suspend_inhibit_cookie:
                    logger.debug(
                        "Acquired suspend inhibitor (cookie %d)",
                        self.suspend_inhibit_cookie,
                    )
        elif self.suspend_inhibit_cookie:
            application.uninhibit(self.suspend_inhibit_cookie)
            logger.debug("Released suspend inhibitor")
            self.suspend_inhibit_cookie = 0

    def update_repeat_button(self, player, repeat_type):
        """Update the repeat button icon and tooltip based on current repeat mode.
        It's lit like the shuffle button while repeat is on."""
        if player.repeat_type == RepeatType.SONG:
            self.repeat_button.set_icon_name("playlist-repeat-one-symbolic")
            self.repeat_button.set_tooltip_text(_("Repeat One"))
        else:
            self.repeat_button.set_icon_name("playlist-repeat-symbolic")
            if player.repeat_type == RepeatType.LIST:
                self.repeat_button.set_tooltip_text(_("Repeat All"))
            else:
                self.repeat_button.set_tooltip_text(_("Repeat Off"))
        # A click toggles the button by itself: it follows the mode instead
        self.repeat_button.set_active(player.repeat_type != RepeatType.NONE)

    def on_song_buffering(self, player, percentage):
        if percentage != 100:
            self.buffer_spinner.set_visible(True)
        else:
            self.buffer_spinner.set_visible(False)

    #
    #   CALLBACKS
    #

    @Gtk.Template.Callback("on_play_button_clicked")
    def on_play_button_clicked(self, btn):
        self.player_object.play_pause()

    def _update_playing_from(self) -> None:
        """Show what the playing track is played from (an album, playlist, mix or
        artist), as TIDAL does; clicking it opens that page"""
        source = self.player_object.get_playing_source()
        kinds = (
            (tidalapi.Album, "album", "library-music-symbolic", "name"),
            (tidalapi.Playlist, "playlist", "view-list-bullet-symbolic", "name"),
            ((tidalapi.Mix, MixV2), "mix", "audio-x-generic-symbolic", "title"),
            (tidalapi.Artist, "artist", "music-artist-symbolic", "name"),
        )
        if source is utils.MY_TRACKS:
            name = source.name
            self.playing_from_icon.set_from_icon_name("heart-filled-symbolic")
            self.playing_from_label.set_label(name)
            self.playing_from_button.set_tooltip_text(
                _("Playing from: {}").format(name)
            )
            self.playing_from_button.set_action_name("win.push-my-tracks-page")
            self.playing_from_button.set_action_target_value(None)
            self.playing_from_button.set_visible(True)
            return
        for cls, kind, icon, name_attr in kinds:
            if isinstance(source, cls):
                name = getattr(source, name_attr, None) or ""
                self.playing_from_icon.set_from_icon_name(icon)
                self.playing_from_label.set_label(name)
                self.playing_from_button.set_tooltip_text(
                    _("Playing from: {}").format(name)
                )
                self.playing_from_button.set_action_name(f"win.push-{kind}-page")
                self.playing_from_button.set_action_target_value(
                    GLib.Variant("s", str(source.id))
                )
                self.playing_from_button.set_visible(True)
                return
        # A track played on its own or from the queue
        self.playing_from_button.set_visible(False)

    def _set_more_menu(self, track) -> None:
        """Give the More button the song menu of the playing track, as on song rows
        (add to a playlist, play next, credits, copy share url, block...)"""
        if self.more_button.get_active():
            return  # open: it stays about its song, see _on_more_button_active
        for obj, handler in getattr(self, "_more_menu_signals", []):
            if obj.handler_is_connected(handler):
                obj.disconnect(handler)
        self._more_menu_signals = []
        self._more_menu = TrackMenu(
            self.more_button, self.more_button, track, self._more_menu_signals
        )
        self.more_button.set_sensitive(True)

    def _on_more_button_active(self, *_args) -> None:
        """The menu was closed: if the next song started meanwhile, it gets that one's.
        A moment later, as what was chosen in it is done after it closes"""

        def update():
            track = self.player_object.playing_track
            menu = getattr(self, "_more_menu", None)
            if track is not None and (menu is None or menu.track is not track):
                self._set_more_menu(track)
            return False

        if not self.more_button.get_active():
            GLib.idle_add(update)

    @Gtk.Template.Callback("on_skip_forward_button_clicked")
    def on_skip_forward_button_clicked_func(self, widget):
        self.player_object.play_next(skip=True)

    @Gtk.Template.Callback("on_skip_backward_button_clicked")
    def on_skip_backward_button_clicked_func(self, widget):
        self.player_object.play_previous()

    @Gtk.Template.Callback("on_home_button_clicked")
    def on_home_button_clicked_func(self, widget):
        self._uncover_page()
        self.navigation_view.pop_to_tag("home")

    @Gtk.Template.Callback("on_explore_button_clicked")
    def on_explore_button_clicked_func(self, widget):
        self._uncover_page()
        # Saved here: a new page gets its tag only once it's loaded
        self.settings.set_string("last-tab", "explore")
        if self.navigation_view.find_page("explore"):
            self.navigation_view.pop_to_tag("explore")
            return

        page = HTExplorePage().load()
        self.navigation_view.push(page)

    @Gtk.Template.Callback("on_collection_button_clicked")
    def on_collection_button_clicked_func(self, widget):
        self._uncover_page()
        self.settings.set_string("last-tab", "collection")
        utils.refresh_favourites()
        if self.navigation_view.find_page("collection"):
            self.navigation_view.pop_to_tag("collection")
            return

        page = HTCollectionPage().load()
        self.navigation_view.push(page)

    @Gtk.Template.Callback("on_repeat_clicked")
    def on_repeat_clicked(self, *args):
        if self.player_object.repeat_type == RepeatType.NONE:
            self.player_object.repeat_type = RepeatType.SONG
        elif self.player_object.repeat_type == RepeatType.LIST:
            self.player_object.repeat_type = RepeatType.NONE
        elif self.player_object.repeat_type == RepeatType.SONG:
            self.player_object.repeat_type = RepeatType.LIST

        self.settings.set_int("repeat", self.player_object.repeat_type)

    @Gtk.Template.Callback("on_in_my_collection_button_clicked")
    def on_in_my_collection_button_clicked(self, btn):
        utils.on_in_to_my_collection_button_clicked(
            btn, self.player_object.playing_track
        )

    def on_block_button_active(self, btn, *args):
        track = self.player_object.playing_track
        if btn.get_active() and track is not None:
            # The menu stays about this song, also if the next one starts while
            # it is open
            self.block_menu_track = track
            utils.fill_block_menu(self.block_menu, track, "win")

    def on_toggle_block_playing_track(self, *args):
        if self.block_menu_track:
            utils.toggle_blocked(self.block_menu_track)

    def on_toggle_block_playing_artist(self, action, parameter):
        if self.block_menu_track:
            artists = utils.get_track_artists(self.block_menu_track)
            utils.toggle_blocked(artists[parameter.get_int16()])

    @Gtk.Template.Callback("on_shuffle_button_toggled")
    def on_shuffle_button_toggled(self, btn):
        self.player_object.shuffle = btn.get_active()

    @Gtk.Template.Callback("on_volume_changed")
    def on_volume_changed_func(self, widget, value):
        if self._volume_from_player:
            return
        # Saved by on_player_volume_changed, which change_volume calls
        self.player_object.change_volume(value)

    def on_player_volume_changed(self, player, value):
        if not player.renderer:
            # The device's own volume isn't this app's
            self._save_volume(value)
        self._show_volume(value)

    def _save_volume(self, value: float) -> None:
        """Save the volume once it stops changing. Each save rewrites the
        settings file, which can take a tenth of a second, and dragging the
        slider changes the volume dozens of times a second."""
        self._volume_to_save = value
        if self._volume_save_timer is not None:
            GLib.source_remove(self._volume_save_timer)
        self._volume_save_timer = GLib.timeout_add(500, self._on_volume_save_timer)

    def _on_volume_save_timer(self) -> bool:
        self._volume_save_timer = None
        self.save_pending_volume()
        return False

    def save_pending_volume(self) -> None:
        """Save a volume change still waiting in _save_volume"""
        if self._volume_save_timer is not None:
            GLib.source_remove(self._volume_save_timer)
            self._volume_save_timer = None
        if self._volume_to_save is not None:
            self.settings.set_double("volume", self._volume_to_save)
            self._volume_to_save = None

    def _show_volume(self, value):
        """Move the slider without sending the value back to the player.
        Returns whether it moved."""
        adjustment = self.volume_button.get_adjustment()
        if abs(adjustment.get_value() - value) < 0.005:
            return False
        self._volume_from_player = True
        try:
            adjustment.set_value(value)
        finally:
            self._volume_from_player = False
        return True

    def _on_window_resized(self, *_args) -> None:
        if self._window_size_timer is not None:
            GLib.source_remove(self._window_size_timer)
        self._window_size_timer = GLib.timeout_add(500, self._on_window_size_timer)

    def _on_window_size_timer(self) -> bool:
        self._window_size_timer = None
        self.save_window_size()
        return False

    def save_window_size(self) -> None:
        if self._window_size_timer is not None:
            GLib.source_remove(self._window_size_timer)
            self._window_size_timer = None
        width, height = self.get_default_size()
        if width > 0 and height > 0:
            if self.settings.get_int("window-width") != width:
                self.settings.set_int("window-width", width)
            if self.settings.get_int("window-height") != height:
                self.settings.set_int("window-height", height)

    def _setup_tab_shortcuts(self) -> None:
        """Alt+1, Alt+2 and Alt+3 open Home, Explore and Collection (#189), and
        Alt+Left goes back from anywhere in the window"""
        shortcuts = Gtk.ShortcutController(scope=Gtk.ShortcutScope.GLOBAL)
        for number, button in enumerate(
            (self.home_button, self.explore_button, self.collection_button), 1
        ):

            def open_tab(_widget, _args, button=button):
                if not self.is_logged_in:
                    return False
                button.emit("clicked")
                return True

            shortcuts.add_shortcut(
                Gtk.Shortcut.new(
                    Gtk.ShortcutTrigger.parse_string(f"<Alt>{number}"),
                    Gtk.CallbackAction.new(open_tab),
                )
            )

        def go_back(*_args):
            # The page stack has Alt+Left too, but only while the focus is in it
            if not self.is_logged_in:
                return False
            return self._uncover_page() or self.navigation_view.pop()

        shortcuts.add_shortcut(
            Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string("<Alt>Left"),
                Gtk.CallbackAction.new(go_back),
            )
        )
        self.add_controller(shortcuts)

    def _setup_playback_shortcuts(self) -> None:
        """TIDAL's playback keys (#204): Space plays or pauses, Ctrl+Left/Right
        go to the previous/next song, Ctrl+R cycles repeat, Ctrl+S toggles
        shuffle, and Ctrl+Up/Down change the volume.

        Handled before the focused widget sees them, otherwise Space presses
        whichever button was clicked last. They're left alone while typing
        (Space, and Ctrl+arrows moving by word), and Space still presses a
        button reached with Tab or the arrow keys, as it should.
        """
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_playback_key)
        keys.connect("key-released", self._on_key_released)
        self.add_controller(keys)
        # The key held down that plays, pauses, shuffles or repeats (its keycode)
        self._held_key = None
        # A key let go in another window isn't noticed here
        self.connect("notify::is-active", self._on_key_released)
        # Whether the focus got where it is by keyboard navigation (Tab, arrows).
        # The focus ring can't tell: GTK shows it after any key, so a button
        # clicked earlier looked keyboard-focused after any shortcut
        self._nav_key_at = 0.0
        self._focus_by_keyboard = False
        self.connect("notify::focus-widget", self._on_focus_moved)
        # Also while the volume slider, opened by hovering, has the keyboard
        popup_keys = Gtk.EventControllerKey(
            propagation_phase=Gtk.PropagationPhase.CAPTURE
        )
        popup_keys.connect("key-pressed", self._on_playback_key)
        popup_keys.connect("key-released", self._on_key_released)
        self.volume_button.get_popup().add_controller(popup_keys)

    def _typing_in(self, widget) -> bool:
        while widget is not None:
            if isinstance(widget, (Gtk.Editable, Gtk.TextView)):
                return True
            widget = widget.get_parent()
        return False

    _NAV_KEYS = (
        Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab, Gdk.KEY_Up, Gdk.KEY_Down,
        Gdk.KEY_Left, Gdk.KEY_Right, Gdk.KEY_Home, Gdk.KEY_End,
        Gdk.KEY_Page_Up, Gdk.KEY_Page_Down,
    )

    def _on_focus_moved(self, *_args) -> None:
        self._focus_by_keyboard = time.monotonic() - self._nav_key_at < 0.5

    def _on_key_released(self, *_args) -> None:
        self._held_key = None

    def _pressed_again(self, keycode) -> bool:
        """Whether this press only repeats because the key is held down: play/pause
        and the like would switch back and forth many times a second"""
        if self._held_key == keycode:
            return True
        self._held_key = keycode
        return False

    @staticmethod
    def _is_letter(event, keyval, letter: int) -> bool:
        """Whether the key is this letter's, also while a layout with other letters
        (Cyrillic, Greek) is in use, where the same key types another one"""
        if Gdk.keyval_to_lower(keyval) == letter:
            return True
        if event is None or Gdk.keyval_to_unicode(keyval) < 0x250:
            return False  # a Latin letter: another shortcut
        return event.matches(letter, Gdk.ModifierType.CONTROL_MASK) != Gdk.KeyMatch.NONE

    def _on_playback_key(self, _controller, keyval, keycode, state) -> bool:
        mods = state & Gtk.accelerator_get_default_mod_mask()
        if keyval in self._NAV_KEYS and not mods & Gdk.ModifierType.CONTROL_MASK:
            self._nav_key_at = time.monotonic()
        if not self.is_logged_in:
            return False
        ctrl = mods == Gdk.ModifierType.CONTROL_MASK
        focus = self.get_focus()
        if self._typing_in(focus):
            return False
        if keyval in (Gdk.KEY_Page_Up, Gdk.KEY_Page_Down) and not mods:
            if _controller.get_widget() is not self:
                return False
            return self._scroll_by_page(focus, keyval == Gdk.KEY_Page_Down)
        player = self.player_object
        event = _controller.get_current_event() if ctrl else None
        if keyval == Gdk.KEY_space and not mods:
            if self._focus_by_keyboard and isinstance(focus, Gtk.Widget):
                # Reached with Tab or the arrows: Space presses it
                if focus.get_focusable() and focus is not self:
                    return False
            if not self._pressed_again(keycode):
                player.play_pause()
        elif ctrl and keyval == Gdk.KEY_Right:
            if player.can_go_next:
                player.play_next(skip=True)
        elif ctrl and keyval == Gdk.KEY_Left:
            if player.can_go_prev:
                player.play_previous()
        elif ctrl and self._is_letter(event, keyval, Gdk.KEY_r):
            if not self._pressed_again(keycode):
                self.on_repeat_clicked()
        elif ctrl and self._is_letter(event, keyval, Gdk.KEY_s):
            if not self._pressed_again(keycode):
                self.shuffle_button.set_active(not self.shuffle_button.get_active())
        elif ctrl and keyval in (Gdk.KEY_Up, Gdk.KEY_Down):
            adjustment = self.volume_button.get_adjustment()
            step = 0.05 if keyval == Gdk.KEY_Up else -0.05
            adjustment.set_value(min(max(adjustment.get_value() + step, 0), 1))
            self._show_volume_briefly()
        else:
            return False
        return True

    @staticmethod
    def _scroller_around(widget):
        """The nearest list around widget that has more than fits on screen"""
        while widget is not None:
            if isinstance(widget, Gtk.ScrolledWindow) and widget.get_mapped():
                adjustment = widget.get_vadjustment()
                if adjustment.get_upper() - adjustment.get_page_size() > 1:
                    return widget
            widget = widget.get_parent()
        return None

    def _page_scroller(self, page):
        """The page's outermost list that has more than fits on screen"""
        widgets = [page] if page is not None else []
        while widgets:
            widget = widgets.pop(0)
            if self._scroller_around(widget) is widget:
                return widget
            child = widget.get_first_child()
            while child is not None:
                widgets.append(child)
                child = child.get_next_sibling()
        return None

    def _scroller_under_mouse(self):
        surface = self.get_surface()
        pointer = self.get_display().get_default_seat().get_pointer()
        if surface is None or pointer is None:
            return None
        inside, x, y, _mask = surface.get_device_position(pointer)
        if not inside:
            return None
        # The window starts inside its surface, after the shadow around it
        left, top = self.get_surface_transform()
        return self._scroller_around(self.pick(x - left, y - top, Gtk.PickFlags.DEFAULT))

    def _scroll_by_page(self, focus, down: bool) -> bool:
        """Page Up/Down scroll by a screenful: the list the keyboard is in,
        otherwise the one under the mouse, otherwise the open page. GTK only
        does it while the keyboard is inside a list, which it seldom is after
        using the mouse, and the song lists take the keys without scrolling.
        A slider with the keyboard (the song's position) keeps them."""
        if isinstance(focus, Gtk.Range):
            return False
        scroller = self._scroller_around(focus) or self._scroller_under_mouse()
        if scroller is None:
            scroller = self._page_scroller(self.navigation_view.get_visible_page())
        if scroller is None:
            return False
        adjustment = scroller.get_vadjustment()
        step = adjustment.get_page_increment() or adjustment.get_page_size() * 0.9
        top = adjustment.get_upper() - adjustment.get_page_size()
        value = adjustment.get_value() + (step if down else -step)
        adjustment.set_value(min(max(value, 0), top))
        # The queue and the lyrics stop following the song for a while
        owner = scroller
        while owner is not None and not hasattr(owner, "scrolled_by_hand"):
            owner = owner.get_parent()
        if owner is not None:
            owner.scrolled_by_hand()
        return True

    def _show_volume_briefly(self) -> None:
        """Show the volume slider while the volume keys are pressed, and close it
        1.5 s after the last one. It doesn't take the keyboard (no autohide), so
        more presses and typing still reach the window."""
        popover = self.volume_button.get_popup()
        if not popover.get_visible():
            popover.set_autohide(False)
            # Otherwise its slider takes the keyboard: the next Ctrl+Up/Down goes
            # to it (a 20 % page step) and typing stops reaching the window
            popover.set_can_focus(False)
            popover.popup()
            self._volume_by_key = True
        if getattr(self, "_volume_key_close_id", 0):
            GLib.source_remove(self._volume_key_close_id)
        self._volume_key_close_id = GLib.timeout_add(1500, self._hide_volume_shown_by_key)

    def _hide_volume_shown_by_key(self) -> bool:
        self._volume_key_close_id = 0
        if getattr(self, "_volume_by_key", False):
            self._volume_by_key = False
            popover = self.volume_button.get_popup()
            # Left open if the pointer went onto it meanwhile, like on hover
            if not any(motion.contains_pointer() for motion in self._volume_motions):
                popover.popdown()
            popover.set_autohide(True)
            popover.set_can_focus(True)
        return False

    def _setup_cover_scroll(self) -> None:
        """Scrolling on the player's cover changes the volume (#257), 1 % per
        wheel step, and shows it over the cover until a second after the last
        step."""
        self._cover_volume_hide_id = 0
        scroll = Gtk.EventControllerScroll(
            flags=Gtk.EventControllerScrollFlags.VERTICAL
        )
        scroll.connect("scroll", self._on_cover_scroll)
        self.cover_overlay.add_controller(scroll)

    def _on_cover_scroll(self, controller, _dx, dy) -> bool:
        if not self.volume_button.get_sensitive():
            # Playing on a device whose volume can't be set: scroll the sidebar
            return False
        if controller.get_unit() == Gdk.ScrollUnit.WHEEL:
            step = -dy * 0.01
        else:
            # Touchpads scroll in pixels: 1 % per 10 px
            step = -dy * 0.001
        adjustment = self.volume_button.get_adjustment()
        adjustment.set_value(min(max(adjustment.get_value() + step, 0), 1))
        self._show_cover_volume(adjustment.get_value())
        return True

    def _show_cover_volume(self, value: float) -> None:
        percent = round(value * 100)
        if percent == 0:
            icon = "audio-volume-muted-symbolic"
        elif percent < 34:
            icon = "audio-volume-low-symbolic"
        elif percent < 67:
            icon = "audio-volume-medium-symbolic"
        else:
            icon = "audio-volume-high-symbolic"
        self.cover_volume_icon.set_from_icon_name(icon)
        self.cover_volume_label.set_label(f"{percent}%")
        self.cover_volume_revealer.set_reveal_child(True)
        if self._cover_volume_hide_id:
            GLib.source_remove(self._cover_volume_hide_id)
        self._cover_volume_hide_id = GLib.timeout_add(1000, self._hide_cover_volume)

    def _hide_cover_volume(self) -> bool:
        self._cover_volume_hide_id = 0
        self.cover_volume_revealer.set_reveal_child(False)
        return False

    def _set_volume_steps(self) -> None:
        """The volume slider's + / − buttons move it 10 % here (GTK's 20 % was too
        much) and the wheel 5 %, like Ctrl+Up/Down: 2 % could hardly be heard. The
        wheel over the cover is there for fine steps. Devices' own volume curves
        are steep at the low end (a TV went from silent to very loud in one press),
        so both move 1 % while playing on one."""
        on_device = self.player_object.renderer is not None
        adjustment = self.volume_button.get_adjustment()
        adjustment.set_step_increment(0.01 if on_device else 0.05)
        adjustment.set_page_increment(0.01 if on_device else 0.1)

    def _setup_volume_button(self) -> None:
        """Let the volume slider move in 1% steps (GTK rounds it to tenths), open it
        when the pointer rests on its button for a moment, as tidal.com does, and
        close it shortly after the pointer leaves the button and slider"""
        widgets = [self.volume_button.get_popup()]
        while widgets:
            widget = widgets.pop()
            if isinstance(widget, Gtk.Scale):
                widget.set_round_digits(2)
                break
            child = widget.get_first_child()
            while child:
                widgets.append(child)
                child = child.get_next_sibling()

        self._volume_open_id = 0
        self._volume_close_id = 0
        self._volume_motions = []
        for widget in (self.volume_button, self.volume_button.get_popup()):
            motion = Gtk.EventControllerMotion()
            motion.connect("enter", self._on_volume_pointer_enter)
            motion.connect("leave", self._on_volume_pointer_leave)
            widget.add_controller(motion)
            self._volume_motions.append(motion)

        # Once the slider is open it gets every event, and the wheel over the
        # button below it did nothing any more. Before the slider's own handling
        # (capture), which goes by its + / − buttons: 10 % a step
        scroll = Gtk.EventControllerScroll(
            flags=Gtk.EventControllerScrollFlags.VERTICAL,
            propagation_phase=Gtk.PropagationPhase.CAPTURE,
        )
        scroll.connect("scroll", self._on_volume_scroll)
        self.volume_button.get_popup().add_controller(scroll)

    def _on_volume_scroll(self, controller, _dx, dy) -> bool:
        """The wheel over the volume button while its slider is open, or over the
        slider: the same steps as before it opens"""
        if not any(motion.contains_pointer() for motion in self._volume_motions):
            return False
        adjustment = self.volume_button.get_adjustment()
        step = -dy * adjustment.get_step_increment()
        if controller.get_unit() != Gdk.ScrollUnit.WHEEL:
            # Touchpads scroll in pixels: a step per 10 px
            step /= 10
        adjustment.set_value(min(max(adjustment.get_value() + step, 0), 1))
        return True

    @staticmethod
    def _from_touch(motion) -> bool:
        device = motion.get_current_event_device()
        return bool(device) and device.get_source() == Gdk.InputSource.TOUCHSCREEN

    def _on_volume_pointer_enter(self, motion, x, y) -> None:
        if self._from_touch(motion):
            return
        if self._volume_close_id:
            GLib.source_remove(self._volume_close_id)
            self._volume_close_id = 0
        popup_open = self.volume_button.get_popup().get_visible()
        if not popup_open and not self._volume_open_id:
            # a short wait, so passing over the button on the way elsewhere
            # doesn't open it
            self._volume_open_id = GLib.timeout_add(250, self._open_volume_popup)

    def _on_volume_pointer_leave(self, motion) -> None:
        if self._from_touch(motion):
            return
        if self._volume_open_id:
            GLib.source_remove(self._volume_open_id)
            self._volume_open_id = 0
        if self._volume_close_id:
            return
        self._volume_close_id = GLib.timeout_add(300, self._close_volume_popup)

    def _open_volume_popup(self) -> bool:
        self._volume_open_id = 0
        if self._volume_motions[0].contains_pointer() and not self._other_menu_open():
            self.volume_button.emit("popup")
        return False

    def _other_menu_open(self) -> bool:
        """Whether a menu is open, like Play On. GTK refuses to open the slider
        over it, but keeps the mouse and keyboard for the slider anyway, so no
        menu or button worked any more until a restart."""
        volume_popup = self.volume_button.get_popup()
        widgets = [self]
        while widgets:
            widget = widgets.pop()
            if (
                isinstance(widget, Gtk.Popover)
                and widget is not volume_popup
                and widget.get_autohide()
            ):
                return True
            child = widget.get_first_child()
            while child:
                if child.get_mapped():
                    widgets.append(child)
                child = child.get_next_sibling()
        return False

    def _close_volume_popup(self) -> bool:
        self._volume_close_id = 0
        if not any(motion.contains_pointer() for motion in self._volume_motions):
            self.volume_button.emit("popdown")
            # Opened by the volume keys, the button doesn't count it as its own
            self.volume_button.get_popup().popdown()
        return False

    @Gtk.Template.Callback("on_output_popover_shown")
    def on_output_popover_shown(self, *args):
        """Look for DLNA devices each time the list is opened"""
        if getattr(self, "_searching_outputs", False):
            return
        self._searching_outputs = True
        self.output_searching_box.set_visible(True)
        self.output_empty_box.set_visible(False)
        self._fill_output_list(getattr(self, "_found_renderers", []))

        def search():
            with ThreadPoolExecutor(max_workers=2) as pool:
                found = [pool.submit(dlna.discover), pool.submit(cast.discover)]
                renderers = []
                for future in found:
                    try:
                        renderers += future.result()
                    except Exception:
                        logger.exception("Couldn't search for devices")
            # A device that does both shows up twice under one name: Chromecast
            # first, it shows the song on the device and reports back better
            renderers.sort(
                key=lambda r: (r.name.lower(), not isinstance(r, cast.CastDevice))
            )
            GLib.idle_add(self._on_outputs_found, renderers)

        threading.Thread(target=search, daemon=True).start()

    def _on_outputs_found(self, renderers):
        self._searching_outputs = False
        self._found_renderers = renderers
        self.output_searching_box.set_visible(False)
        # Nothing answered: often a firewall (#221), see the README
        self.output_empty_box.set_visible(
            not renderers and self.player_object.renderer is None
        )
        self._fill_output_list(renderers)
        return False

    @Gtk.Template.Callback("on_output_help_clicked")
    def on_output_help_clicked(self, *args):
        self.output_popover.popdown()
        Gio.AppInfo.launch_default_for_uri(dlna.HELP_URL, None)

    def _fill_output_list(self, renderers):
        current = self.player_object.renderer
        if current and all(r != current for r in renderers):
            # Still playing on it, even if it didn't answer this time
            renderers = [current, *renderers]
        self.output_list.remove_all()
        for renderer in [None, *renderers]:
            box = Gtk.Box(spacing=12, margin_top=6, margin_bottom=6)
            box.append(
                Gtk.Image(
                    icon_name="audio-speakers-symbolic" if renderer else "computer-symbolic"
                )
            )
            names = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                hexpand=True,
                valign=Gtk.Align.CENTER,
            )
            names.append(
                Gtk.Label(
                    label=renderer.name if renderer else _("This Computer"),
                    xalign=0,
                    ellipsize=Pango.EllipsizeMode.END,
                )
            )
            if renderer:
                # Which way it plays there: devices that do both are listed twice
                kind = "Chromecast" if isinstance(renderer, cast.CastDevice) else "DLNA"
                names.append(
                    Gtk.Label(
                        label=kind, xalign=0, css_classes=["caption", "dim-label"]
                    )
                )
            box.append(names)
            check = Gtk.Image(icon_name="object-select-symbolic")
            check.set_visible(renderer == current)
            box.append(check)
            row = Gtk.ListBoxRow(child=box)
            row.renderer = renderer
            self.output_list.append(row)

    @Gtk.Template.Callback("on_output_row_activated")
    def on_output_row_activated(self, _list, row):
        self.output_popover.popdown()
        self.player_object.set_renderer(row.renderer)

    def on_renderer_changed(self, *args):
        renderer = self.player_object.renderer
        self._set_volume_steps()
        self._set_device_quality_tooltip()
        if renderer:
            self.output_button.add_css_class("accent")
            self.output_button.set_tooltip_text(_("Playing on {}").format(renderer.name))
        else:
            self.output_button.remove_css_class("accent")
            self.output_button.set_tooltip_text(_("Play On"))

    @Gtk.Template.Callback("on_slider_seek")
    def on_slider_seek(self, _range, _scroll, value):
        # change-value comes before the slider takes the new value
        seek_fraction = min(max(value, 0.0), 1.0)

        if abs(seek_fraction - self.previous_fraction) == 0.0:
            return

        # Dragging calls this dozens of times a second, so the song only jumps once
        # the slider stays still or is let go
        self._cancel_slider_seek()
        self._seek_timer = GLib.timeout_add(SEEK_WAIT, self._seek_to_slider)

        duration_secs = self.duration / Gst.SECOND
        position_secs = seek_fraction * duration_secs
        self.time_played_label.set_label(utils.pretty_duration(position_secs))
        self.lyrics_widget.set_time(position_secs)
        self.small_progress_bar.set_fraction(seek_fraction)
        self.previous_fraction = seek_fraction

    def _on_progress_bar_event(self, controller, _event) -> bool:
        # The event given here is None in Python
        event = controller.get_current_event()
        if self._seek_timer and event and event.get_event_type() in (
            Gdk.EventType.BUTTON_RELEASE,
            Gdk.EventType.TOUCH_END,
        ):
            self._seek_to_slider()
        return False

    def _seek_to_slider(self) -> bool:
        self._cancel_slider_seek()
        self.player_object.seek(self.previous_fraction, fade=True)
        return GLib.SOURCE_REMOVE

    def _cancel_slider_seek(self) -> None:
        if self._seek_timer:
            GLib.source_remove(self._seek_timer)
            self._seek_timer = 0

    @Gtk.Template.Callback("on_seek_from_lyrics")
    def on_seek_from_lyrics(self, lyrics_widget, time_ms):
        # The fraction is taken back to a time with this same length by seek()
        duration = self.player_object.query_duration() or self.duration
        if not duration:
            return

        # Exactly at the line, not at the keyframe before it, which can be
        # seconds earlier and showed the line above. A little inside the line,
        # as turning it into a fraction and back can round down
        target = (time_ms + 20) * Gst.MSECOND
        self.player_object.seek(target / duration, accurate=True, fade=True)

    def on_next_songs_changed(self, *args):
        if self.queue_widget.get_mapped():
            self.queue_widget.update_next_songs(self.player_object)
        else:
            self.queue_widget_updated = False

    def on_song_added_to_queue(self, *args):
        # The queue changed (added, removed, moved, cleared): keep it for a restart
        self.save_queue()
        if self.queue_widget.get_mapped():
            self.queue_widget.update_next_songs(self.player_object)
            self.queue_widget_updated = True
        else:
            self.queue_widget_updated = False

    @Gtk.Template.Callback("on_queue_widget_mapped")
    def on_queue_widget_mapped(self, *args):
        if not self.queue_widget_updated:
            self.queue_widget.update_all(self.player_object)
            self.queue_widget_updated = True
        self.queue_widget.scroll_to_playing()

    @Gtk.Template.Callback("on_navigation_view_page_popped")
    def on_navigation_view_page_popped_func(self, nav_view, nav_page):
        nav_page.disconnect_all()

    @Gtk.Template.Callback("on_visible_page_changed")
    def on_visible_page_changed(self, nav_view, *args):
        tag = self.navigation_view.get_visible_page().get_tag()
        match tag:
            case "home":
                self.home_button.set_active(True)
                self._refresh_home()
            case "explore":
                self.explore_button.set_active(True)
            case "collection":
                self.collection_button.set_active(True)
        if tag in ("home", "explore", "collection"):
            # Opened again at the next start (also when Back leads to it)
            self.settings.set_string("last-tab", tag)

    def _refresh_home(self, *_args) -> None:
        """Load Home again if it's old. Only when it comes into view: going back to
        it, or opening the window again after it was closed to the background"""
        page = self.navigation_view.get_visible_page()
        if page is not None and page.get_tag() == "home":
            page.refresh_if_old()

    def _place_queue(self, *args) -> None:
        """Put the queue in the right-side panel on desktop, and in the Queue tab
        in the phone layout"""
        desktop = self.multilayout_view.get_layout_name() == "desktop"
        target = self.queue_panel_box if desktop else self.queue_tab_box
        if self.queue_widget.get_parent() is not target:
            self.queue_widget.get_parent().remove(self.queue_widget)
            target.append(self.queue_widget)
            # A new parent only adds its state: the queue would stay greyed out
            # and unclickable from the player panel, which is off until login.
            # Turning it off and on takes its state from the new parent again.
            self.queue_widget.set_sensitive(False)
            self.queue_widget.set_sensitive(True)
        self.queue_widget.set_drag_whole_rows(desktop)
        self.queue_page.set_visible(not desktop)
        self.queue_button.set_visible(desktop)
        if desktop and self.sidebar_stack.get_visible_child_name() == "queue":
            self.sidebar_stack.set_visible_child_name("player")

    def _before_page_opens(self) -> None:
        """On a phone the open player covers the page: it closes to show it"""
        self.bottom_sheet.set_open(False)
        self._uncover_page()

    def _uncover_page(self) -> bool:
        """Close the queue if it's in the page's place, in a window too narrow for
        both. Tells whether it was"""
        queue = self.queue_split_view
        covered = (
            self.multilayout_view.get_layout_name() == "desktop"
            and queue.get_collapsed()
            and queue.get_show_sidebar()
        )
        if covered:
            queue.set_show_sidebar(False)
        return covered

    def _size_player(self, _view=None, _param=None, animate=False) -> None:
        """The player gets narrower while the queue is beside the page, so the page
        keeps more of the window"""
        queue = self.queue_split_view
        beside = queue.get_show_sidebar() and not queue.get_collapsed()
        share = 0.25 if beside else 0.35
        if self._player_animation:
            self._player_animation.pause()
            self._player_animation = None
        if not animate:
            self.player_split_view.set_sidebar_width_fraction(share)
            return
        # As fast as the queue slides in
        self._player_animation = Adw.SpringAnimation.new(
            self.player_split_view,
            self.player_split_view.get_sidebar_width_fraction(),
            share,
            Adw.SpringParams.new(1, 0.5, 500),
            Adw.PropertyAnimationTarget.new(
                self.player_split_view, "sidebar-width-fraction"
            ),
        )
        self._player_animation.set_epsilon(0.001)
        self._player_animation.play()

    @Gtk.Template.Callback("on_sidebar_page_changed")
    def on_sidebar_page_changed(self, *args):
        if self.sidebar_stack.get_visible_child_name() == "player":
            self.playing_track_widget.set_visible(False)
        else:
            self.playing_track_widget.set_visible(True)

    def on_shuffle_changed(self, *args):
        self.shuffle_button.set_active(self.player_object.shuffle)
        self.settings.set_boolean("shuffle", self.player_object.shuffle)
        self.save_last_playing_thing()

    def update_slider(self, *args, new_song=False):
        """Update the progress bar and playback information.

        Called periodically to update the progress bar, song duration, current position
        and volume level.

        Args:
            new_song: called for a song change, not by the timer
        """
        # Just copy the duration from player here to avoid ui desync from player object
        self.duration = self.player_object.duration
        end_value = self.duration / Gst.SECOND

        # Follow changes from elsewhere (the system's mixer)
        if self.player_object.volume_available:
            volume = self.player_object.query_volume()
            if self._show_volume(volume) and not self.player_object.renderer:
                self._save_volume(volume)
        self.duration_label.set_label(utils.pretty_duration(end_value))

        if new_song:
            # The place was picked in the song before
            self._cancel_slider_seek()
        elif self._seek_timer:
            # The slider stays where it's dragged
            return

        position_ns = self.player_object.query_position(default=None)
        if position_ns is None:
            if new_song and not self.player_object.seek_after_sink_reload:
                # A song that hasn't started (Next or Back while paused): its start.
                # Only the time went to 0:00, the slider stayed where the song
                # before was paused
                self._show_position(0)
            else:
                self.time_played_label.set_label(utils.pretty_duration(0))
            return
        self._show_position(position_ns / Gst.SECOND)

    def _show_position(self, position: float) -> None:
        """Show a place in the song (in seconds) on the slider, the small progress
        bar, the time label and the lyrics"""
        end_value = self.duration / Gst.SECOND
        self.lyrics_widget.set_time(position)
        self.time_played_label.set_label(utils.pretty_duration(position))

        fraction = position / end_value if end_value else 0
        self.small_progress_bar.set_fraction(fraction)
        self.progress_bar.get_adjustment().set_value(fraction)
        self.previous_fraction = fraction

    def on_player_seeked(self, _player, _old_position, new_position):
        """The song jumped (Back to its start, the lyrics, the slider): show the
        new place at once. The timer that moves the slider only runs while
        playing, so a jump while paused left it where it was."""
        self._cancel_slider_seek()
        self._show_position(new_position)

    def on_external_lyrics_changed(self, *_args):
        track = self.player_object.playing_track
        if track is not None:
            threading.Thread(
                target=self.th_add_lyrics_to_page, args=(track,), daemon=True
            ).start()

    def th_add_lyrics_to_page(self, track=None):
        track = track or self.player_object.playing_track
        if track is None:
            return
        external = self.settings.get_boolean("external-lyrics")
        try:
            found = lyrics.fetch(track, external)
        except Exception:
            logger.exception("lyrics")
            found = None
        GLib.idle_add(self._show_lyrics, track, found)

    def _show_lyrics(self, track, found) -> bool:
        # Skipping fast, an earlier song's lyrics can come after this one's
        if track is not self.player_object.playing_track:
            return False
        if found:
            self.lyrics_widget.set_lines(*found)
        else:
            self.lyrics_widget.clear()
        return False

    def select_quality(self, pos):
        match pos:
            case 0:
                self.session.audio_quality = Quality.low_96k
            case 1:
                self.session.audio_quality = Quality.low_320k
            case 2:
                self.session.audio_quality = Quality.high_lossless
            case 3:
                self.session.audio_quality = Quality.hi_res_lossless

        self.settings.set_int("quality", pos)

    def change_audio_sink(self, sink):
        if self.settings.get_int("preferred-sink") != sink:
            self.player_object.change_audio_sink(sink)
            self.settings.set_int("preferred-sink", sink)

    def change_alsa_device(self, device: str):
        if self.settings.get_string("alsa-device") != device:
            self.settings.set_string("alsa-device", device)
            self.player_object.alsa_device = device
            self.player_object.change_audio_sink(
                self.settings.get_int("preferred-sink")
            )

    def change_jack_connect(self, destination: str) -> None:
        if self.settings.get_string("jack-connect") != destination:
            self.settings.set_string("jack-connect", destination)
            self.player_object.jack_connect = destination
            if self.settings.get_int("preferred-sink") == AudioSink.JACK:
                self.player_object.change_audio_sink(AudioSink.JACK)

    def on_customize_home(self, *_args) -> None:
        """Pick which of TIDAL's rows Home shows. A row stays hidden by its id,
        so rows whose title changes (the genre rows) stay hidden too."""
        home = self.navigation_view.find_page("home")
        rows = getattr(home, "rows", None) or []
        hidden = dict(self.settings.get_value("home-hidden-rows").unpack())

        dialog = Adw.PreferencesDialog(title=_("Customize Home"))
        page = Adw.PreferencesPage()

        my_tracks_group = Adw.PreferencesGroup()
        my_tracks_row = Adw.SwitchRow(
            title=_("My Tracks"),
            subtitle=_("Always show a button to your liked songs at the top"),
        )
        self.settings.bind(
            "home-my-tracks", my_tracks_row, "active", Gio.SettingsBindFlags.DEFAULT
        )
        my_tracks_row.connect(
            "notify::active",
            lambda *_: home.apply_hidden_rows() if home is not None else None,
        )
        my_tracks_group.add(my_tracks_row)
        page.add(my_tracks_group)

        group = Adw.PreferencesGroup(
            description=_("Turn off the rows you don't want on Home")
        )
        page.add(group)
        dialog.add(page)

        def add_row(module_id, title, subtitle=None):
            row = Adw.SwitchRow(
                title=title or module_id,
                use_markup=False,
                active=module_id not in hidden,
            )
            if subtitle:
                row.set_subtitle(subtitle)
            row.connect("notify::active", on_toggled, module_id, title)
            group.add(row)

        def on_toggled(row, _pspec, module_id, title):
            if row.get_active():
                hidden.pop(module_id, None)
            else:
                hidden[module_id] = title
            self.settings.set_value(
                "home-hidden-rows", GLib.Variant("a{ss}", hidden)
            )
            if home is not None:
                home.apply_hidden_rows()

        shown_ids = set()
        for module_id, title, _widget in rows:
            if module_id in shown_ids:
                continue
            shown_ids.add(module_id)
            subtitle = None
            if module_id.startswith("BASED_ON_YOUR_INTERESTS"):
                subtitle = _("Genre picks based on what you listen to")
            add_row(module_id, title, subtitle)
        # Hidden rows TIDAL didn't send today, so they can be turned back on
        for module_id, title in hidden.items():
            if module_id not in shown_ids:
                add_row(module_id, title, _("Not on Home today"))

        dialog.present(self)

    def change_normalization(self, state):
        if self.player_object.normalize != state:
            self.player_object.normalize = state
            self.settings.set_boolean("normalize", state)
            # recreate audio pipeline, kinda dirty ngl
            self.player_object.change_audio_sink(
                self.settings.get_int("preferred-sink")
            )

    def change_output_rate(self, rate: int) -> None:
        if self.settings.get_int("output-rate") != rate:
            self.settings.set_int("output-rate", rate)
            self.player_object.output_rate = rate
            self.player_object.change_audio_sink(
                self.settings.get_int("preferred-sink")
            )

    def change_fade_on_pause(self, state):
        if self.settings.get_boolean("fade-on-pause") != state:
            self.player_object.fade_on_pause = state
            self.settings.set_boolean("fade-on-pause", state)

    def change_quadratic_volume(self, state):
        if self.settings.get_boolean("quadratic-volume") != state:
            self.player_object.quadratic_volume = state
            self.settings.set_boolean("quadratic-volume", state)

    def change_video_covers_enabled(self, state):
        if self.settings.get_boolean("video-covers") != state:
            self.video_covers_enabled = state and self.videoplayer.available
            self.settings.set_boolean("video-covers", state)

            album = self.player_object.song_album
            if not album:
                return

            self.videoplayer.pause()
            self.videoplayer.clear()
            self.video_cover_album = None
            # The song just started: its moving cover was still to come
            self.video_cover_pending = None
            if self.video_cover_timer:
                GLib.source_remove(self.video_cover_timer)
                self.video_cover_timer = 0
            # ... or still downloading
            if self.image_canc:
                self.image_canc.cancel()
            self.image_canc = Gio.Cancellable.new()

            dimensions = self._cover_dimensions()

            if self.video_covers_enabled and album.video_cover:
                self._load_video_cover(album)
            else:
                threading.Thread(
                    target=utils.add_picture,
                    args=(
                        self.playing_track_picture,
                        album,
                        dimensions,
                        self.image_canc,
                    ),
                ).start()

    def change_discord_rpc_enabled(self, state):
        if self.settings.get_boolean("discord-rpc") != state:
            self.settings.set_boolean("discord-rpc", state)
            self.player_object.set_discord_rpc(state)

    def on_hide_ai_music_changed(self, settings, key):
        ai.set_hidden(settings.get_boolean(key))
        if ai.get_hidden():
            utils.send_toast(_("AI-generated tracks are now hidden"), 2)
        self.player_object.skip_hidden()

    def _set_skipped_regions(self):
        regions.set_skipped(
            self.settings.get_strv("skip-regions"),
            self.settings.get_boolean("skip-other-alphabets"),
            self.settings.get_strv("skip-genres"),
        )

    def on_skipped_regions_changed(self, *_args):
        self._set_skipped_regions()
        self.player_object.skip_regions()

    #
    #   PAGES ACTIONS CALLBACKS
    #

    def on_push_artist_page(self, action, parameter):
        item_id = parameter.get_string()
        if item_id == "":
            return
        utils.push_page(
            f"artist-{item_id}", lambda: HTArtistPage.new_from_id(item_id).load()
        )

    def on_push_album_page(self, action, parameter):
        item_id = parameter.get_string()
        if item_id == "":
            return
        utils.push_page(
            f"album-{item_id}", lambda: HTAlbumPage.new_from_id(item_id).load()
        )

    def on_push_track_credits_page(self, action, parameter):
        item_id = parameter.get_string()
        if item_id == "":
            return
        utils.push_page(
            f"track-credits-{item_id}",
            lambda: HTCreditsPage.new_for_track(item_id).load(),
        )

    def on_push_album_info_page(self, action, parameter):
        item_id = parameter.get_string()
        if item_id == "":
            return
        utils.push_page(
            f"album-info-{item_id}", lambda: HTCreditsPage.new_for_album(item_id).load()
        )

    def on_push_folder_page(self, action, parameter):
        """Open one of the user's playlist folders: its playlists and folders"""
        folder = utils.folders.get(parameter.get_string())
        if folder is None:
            return

        def make_page():
            page = HTFromFunctionPage(folder.name or _("Folder"))
            contents = []

            def load(limit=50, offset=0):
                # All at once in the chosen order (asked again from the start)
                if offset == 0:
                    contents[:] = utils.folder_contents(folder.id)
                return contents[offset : offset + limit]

            page.set_function(load)
            page.enable_search(_("Filter by name"), 50)
            page.enable_sort("playlists")

            def on_deleted():
                if self.navigation_view.find_page("collection"):
                    self.navigation_view.pop_to_tag("collection")
                else:
                    self.navigation_view.pop()

            menu, actions = utils.folder_menu(folder, on_deleted)
            button = Gtk.MenuButton(
                icon_name="view-more-symbolic", tooltip_text=_("Folder Options")
            )
            button.insert_action_group("folder", actions)
            page.builder.get_object("_header_bar").pack_end(button)
            button.set_menu_model(menu)

            utils.reload_when_playlists_change(page, lambda: folder.name or _("Folder"))
            return page.load()

        utils.push_page(f"folder-{folder.id}", make_page)

    def on_push_playlist_page(self, action, parameter):
        item_id = parameter.get_string()
        if item_id == "":
            return
        utils.push_page(
            f"playlist-{item_id}", lambda: HTPlaylistPage.new_from_id(item_id).load()
        )

    def on_push_my_tracks_page(self, *args):
        """Open the saved tracks, newest first, as the Collection page's Tracks"""

        def make_page():
            page = HTFromFunctionPage(_("My Tracks"))
            tracks = utils.sorted_fetch("tracks", utils.session.user.favorites.tracks)
            page.set_function(
                lambda limit=50, offset=0: tracks(limit=limit, offset=offset)
            )
            page.auto_load.source = utils.MY_TRACKS
            page.enable_play(utils.MY_TRACKS)
            page.enable_search(_("Filter by title, artist or album"), 1000)
            page.enable_sort("tracks")
            return page.load()

        utils.push_page("my-tracks", make_page)

    def on_push_mix_page(self, action, parameter):
        item_id = parameter.get_string()
        if item_id == "":
            return
        utils.push_page(
            f"mix-{item_id}", lambda: HTMixPage.new_from_id(item_id).load()
        )

    def on_push_track_radio_page(self, action, parameter):
        item_id = parameter.get_string()
        if item_id == "":
            return
        utils.push_page(
            f"track-radio-{item_id}", lambda: HTMixPage.new_from_track(item_id).load()
        )

    def on_push_artist_radio_page(self, action, parameter):
        item_id = parameter.get_string()
        if item_id == "":
            return
        utils.push_page(
            f"artist-radio-{item_id}", lambda: HTMixPage.new_from_artist(item_id).load()
        )

    #
    #
    #

    def create_action_with_target(
        self, name: str, target_type: GLib.VariantType, callback: Callable
    ):
        """Create a new GAction with a target parameter.

        Args:
            name (str): The action name
            target_type: The GVariant type for the target parameter
            callback: The callback function to execute when action is triggered
        """

        action = Gio.SimpleAction.new(name, target_type)
        action.connect("activate", callback)
        self.add_action(action)
        return action
