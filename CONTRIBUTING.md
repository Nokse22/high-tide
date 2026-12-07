# Contributing to High Tide

We would love for you to contribute to High Tide!

## Filing a bug

Please file issues for bugs on our [issue tracker](https://github.com/Nokse22/high-tide/issues).

## Asking for Help

You can find High Tide contributors on our Matrix
channel at [#high-tide:matrix.org](https://matrix.to/#/%23high-tide:matrix.org).
If you have any questions, we'd be happy to help you.

## Licensing

Contributions should be licensed under the **GPL-3**. 

## Translations

Translations are managed through the `gettext` library. The files that are used for translation are located in `/po`.

Translation tools such as [PoEdit](https://poedit.net/) exist, that allow you to update translation strings in a more intuitive way.

### Updating the .pot file
<!-- TODO: Make a github action that does this automatically -->
If you've made an update that moves translations around, or you added translations, you can use the following command to update the Portable Object Template (.pot) file : 
```sh
xgettext --files-from=po/POTFILES --output=po/high-tide.pot --from-code=UTF-8 --add-comments --keyword=_ --keyword=C_:1c,2
```

## Commits and Pull Requests

- Keep a pull request to one change, ideally one commit. Squash fix-ups before asking for review.
- Write the title as what the commit does, starting with a verb: "Fix the queue jumping after removing a song", "Add a fade on pause and play".
- Make the commit message descriptive: say what was wrong or missing and what changed.
- Link the issue in the description ("Fixes #123").
- Feel free to add yourself among the contributors in `main.py` -> `on_about_action` -> `developers`.

## Tests

The tests in `tests/` run on every pull request, inside the built Flatpak, with no window, login or network. They read saved TIDAL answers from `tests/data/`, and anything they keep in the keyring goes to a throwaway file. To run them on your own build:

```bash
flatpak run --filesystem="$PWD/tests:ro" --command=python3 io.github.nokse22.high-tide -m unittest discover -s "$PWD/tests" -v
```

When you fix a bug or add something that can be checked without TIDAL, add a test for it there.

## Coding Style and Best Practices

This project follows a specific coding style. Please adhere to these guidelines when contributing code.

### Style

- Use clear, descriptive method and variables names that indicate their purpose
- Use consistent indentation (4 spaces) for continuation lines
- Do not have lines longer than 88 characters, use multiple lines
- Group related assignments together for better code organization
- Use the prefix `HT` for custom widgets and objects like `HTCustomWidget`
- Use descriptive names for thread target methods (prefix with `th_` for thread methods)

### Threading and Asynchronous Operations

- Always handle exceptions in threaded operations
- Use `GLib.idle_add()` for UI updates from background threads

```python
def th_function(self):
    """This function will always be called in a thread"""
    try:
        self.this_call_might_fail()
    except Exception:
        logger.exception(f"Error while ...")
        GLib.idle_add(self.on_failed)
    else:
        utils.get_favourites()
        GLib.idle_add(self.on_success)

threading.Thread(target=self.th_function, args=()).start()
```

### Error Handling

- Always include appropriate exception handling for external API calls
- Use descriptive error messages or at least write the error to the console using a logger
- Provide fallback behavior when operations fail

```python
try:
    self.this_call_might_fail()
except Exception:
    logger.exception("<Description>")
```

### Signals and memory management

When making a custom widget or object inherit from `IDisconnectable`, it provides a way
to disconnect signals, unbind bindings so memory will be freed when it is deleted

```python
class HTCustomWidget(Gtk.Box, IDisconnectable):
    __gtype_name__ = 'HTCustomWidget'

    """A custom widget"""

    def __init__(self, _item):
        IDisconnectable.__init__(self)
        super().__init__()
```
And connect signals adding them to `self.signal` (provided by `IDisconnectable`) so they are
automatically disconnected when the object is deleted. Also add other objects child of the first
to `self.disconnectables` so they can be disposed too.

```python
self.signals.append((
    self.object,
    self.object.connect(
        "signal-name", self.signal_callback)))

self.disconnectables.append(tracks_list_widget)
```

### UI and Accessibility

- Leverage the [GNOME Human Interface Guidelines](https://developer.gnome.org/hig/) principles
- When using symbolic icons always add a tooltip
- Remember to mark all user facing strings as translatable

```
// This is blueprint
Label {
  label: _("Album");
}
```
```python
self.label.set_label(_("Album"))
```

### Documentation and Organization

Most functions should be obvious what they do from the name, and
parameters. Add additional documentation only when it makes sense.

Use comment blocks to separate major sections of functionality for long files like this:

```python
#
#   SECTION NAME
#
```
