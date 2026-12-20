# Starts High Tide, makes its window the size of a phone, upright and on its side,
# and a small desktop window, and checks that the player and the buttons of the album,
# playlist, mix and artist pages fit and are in view without scrolling. Used by the
# Flatpak workflow, inside the sandbox:
#   python3 phone-check.py [script [args...]]   (default /app/bin/high-tide)

import os
import runpy
import sys
import traceback
from types import SimpleNamespace

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

script = sys.argv[1] if len(sys.argv) > 1 else "/app/bin/high-tide"
sys.argv = [script] + sys.argv[2:]

# What a 360x720 phone leaves the app, next to the system's own bars
SIZES = {"upright": (360, 670), "on its side": (720, 310)}
# The player beside a page just too wide for the phone layout
SIZES["small window"] = (840, 670)
PAGES = ("tracks_list_template", "artist_page_template")
LONG = "A Song With a Title Much Longer Than Any Phone Is Wide (Remastered)"
problems = []


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


def expect(ok, what):
    print(f"{'ok' if ok else 'PROBLEM'}: {what}", flush=True)
    if not ok:
        problems.append(what)


def settle(window, frames=4):
    """Let the window draw a few times: a layout changes over several frames, and
    the virtual display draws just one a second"""
    loop = GLib.MainLoop()
    left = [frames]

    def tick(*args):
        left[0] -= 1
        if left[0] > 0:
            return True
        loop.quit()
        return False

    window.add_tick_callback(tick)
    GLib.timeout_add_seconds(20, loop.quit)
    loop.run()


def fill_player(window):
    """Everything the player can show at once, with a cover as big as they come"""
    pixels = GLib.Bytes.new(bytes(1280 * 1280 * 3))
    window.playing_track_picture.set_paintable(
        Gdk.MemoryTexture.new(1280, 1280, Gdk.MemoryFormat.R8G8B8, pixels, 1280 * 3)
    )
    window.song_title_label.set_label(LONG)
    window.artist_label.set_label(LONG)
    window.explicit_label.set_visible(True)
    window.ai_label.set_visible(True)
    window.playing_from_label.set_label(LONG)
    window.playing_from_button.set_visible(True)
    window.quality_label.set_label("24-bit · 192 kHz")
    window.quality_label.set_visible(True)


def check_player(window, name):
    panel = window.sidebar_stack.get_visible_child()
    scroll = next(w for w in walk(panel) if isinstance(w, Gtk.ScrolledWindow))
    height = scroll.get_vadjustment()
    expect(
        0 < height.get_upper() <= height.get_page_size(),
        f"{name}: the player needs {height.get_upper():.0f} px of height "
        f"and has {height.get_page_size():.0f}",
    )
    cover = window.playing_track_picture
    expect(
        cover.get_height() >= 64, f"{name}: the cover is {cover.get_height()} px high"
    )


def check_opened_from_player(window, name):
    """A page opened from the open player isn't hidden behind it"""
    from high_tide.lib import utils

    window.bottom_sheet.set_open(True)
    utils.push_page("made-up", lambda: Adw.NavigationPage(title=LONG))
    settle(window)
    expect(
        not window.bottom_sheet.get_open(),
        f"{name}: the player closes when a page is opened from it",
    )
    page = window.navigation_view.get_visible_page()
    page.disconnect_all = lambda: None  # what the window calls on its pages
    window.navigation_view.pop()


def check_bottom_bar(window, name):
    """The page ends where the bar below it starts, with larger text too"""
    settings = Gtk.Settings.get_default()
    dpi = settings.get_property("gtk-xft-dpi")
    for scale in (1, 1.5):
        settings.set_property("gtk-xft-dpi", int(96 * 1024 * scale))
        settle(window)
        bar = window.bottom_sheet.get_bottom_bar_height()
        left = window.bottom_sheet.get_height() - window.navigation_view.get_height()
        expect(
            0 < bar == left,
            f"{name}: with text x{scale} the bar is {bar} px high "
            f"and the page leaves it {left}",
        )
    settings.set_property("gtk-xft-dpi", dpi)
    settle(window)


def open_page(window, template):
    """One of the app's pages with made-up names and all its buttons shown"""
    from high_tide.pages.page import Page

    path = f"/io/github/nokse22/high-tide/ui/pages_ui/{template}.ui"
    builder = Gtk.Builder.new_from_resource(path)
    for part in builder.get_objects():
        if isinstance(part, (Gtk.Button, Gtk.MenuButton)):
            part.set_visible(part.get_buildable_id() != "_artist_button")
        elif isinstance(part, Gtk.Label):
            part.set_label(LONG)
    page = Page()
    page.append(builder.get_object("_main"))
    page.fit_header(builder)
    page.content_stack.set_visible_child_name("content")
    window.navigation_view.push(page)
    settle(window)
    return page, builder


def check_page(window, template, name):
    page, builder = open_page(window, template)
    header = builder.get_object("multi_layout_view")
    needs = header.measure(Gtk.Orientation.HORIZONTAL, -1).minimum
    has = window.navigation_view.get_width()
    expect(
        0 < needs <= has, f"{name}: {template} needs {needs} px of width and has {has}"
    )
    found, play = builder.get_object("_play_button").compute_bounds(
        page.scrolled_window
    )
    bottom = play.get_y() + play.get_height()
    room = page.scrolled_window.get_height()
    expect(
        found and 0 < bottom <= room,
        f"{name}: {template}'s buttons end at {bottom:.0f} px of the {room} in view",
    )
    window.navigation_view.pop()


def check_song_row(window, name):
    """The button shown only under a mouse takes no space in the phone layout"""
    from high_tide.lib import utils
    from high_tide.widgets import HTGenericTrackWidget

    utils.add_image = lambda *_args: None  # the made-up song has no cover
    album = SimpleNamespace(id=1, name=LONG, cover=None)
    artist = SimpleNamespace(id=1, name=LONG)
    track = SimpleNamespace(
        id=1,
        name=LONG,
        full_name=LONG,
        album=album,
        artist=artist,
        artists=[artist],
        explicit=True,
        available=True,
        duration=200,
    )
    row = HTGenericTrackWidget(track)
    rows = Gtk.ListBox()
    rows.append(row)
    page = Adw.NavigationPage(title=LONG, child=rows)
    page.disconnect_all = row.disconnect_all  # what the window calls on its pages
    window.navigation_view.push(page)
    settle(window)
    phone = window.multilayout_view.get_layout_name() == "mobile"
    expect(
        row.queue_button.get_visible() is not phone,
        f"{name}: a song's Add to Queue button is {'left out' if phone else 'there'}",
    )
    window.navigation_view.pop()


def check():
    try:
        window = Gio.Application.get_default().props.active_window
        Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
        fill_player(window)
        # Upright again at the end: turning the phone back has to work too
        for name in ("upright", "on its side", "small window", "upright"):
            width, height = SIZES[name]
            window.set_default_size(width, height)
            settle(window)
            size = (window.get_width(), window.get_height())
            expect(
                size == (width, height), f"{name}: the window is {size[0]}x{size[1]}"
            )
            for sheet in walk(window):
                if isinstance(sheet, Adw.BottomSheet):
                    sheet.set_open(True)
            settle(window)
            check_player(window, name)
            for sheet in walk(window):
                if isinstance(sheet, Adw.BottomSheet):
                    sheet.set_open(False)
            for template in PAGES:
                check_page(window, template, name)
            check_song_row(window, name)
            if window.multilayout_view.get_layout_name() == "mobile":
                check_opened_from_player(window, name)
                check_bottom_bar(window, name)
    except Exception:
        traceback.print_exc()
        problems.append("the check itself failed")
    print(f"Phone check {'failed' if problems else 'passed'}", flush=True)
    os._exit(1 if problems else 0)


GLib.timeout_add_seconds(8, check)
runpy.run_path(script, run_name="__main__")
print("Phone check failed: High Tide quit before the check", flush=True)
sys.exit(1)
