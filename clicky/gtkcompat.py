"""Pin the GObject-Introspection versions before anything imports them.

GTK 3 and GTK 4 typelibs can both be installed. Whichever namespace is resolved
first wins for the whole process, so every Clicky module imports this first.
"""

import gi

for _namespace, _version in (
    ("Gdk", "3.0"),
    ("Gtk", "3.0"),
    ("GdkX11", "3.0"),
    ("GdkPixbuf", "2.0"),
    ("Pango", "1.0"),
    ("PangoCairo", "1.0"),
):
    try:
        gi.require_version(_namespace, _version)
    except ValueError:
        pass
