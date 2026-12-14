"""
Example plugin - brings a skin, "High contrast (example)", that can then be picked in Settings > UI > Skin.

A skin is a YAML file of colours and sizes for the app's own CSS variables, no code and no CSS of its
own. This package is only the way to hand one out with pip: the same file dropped into the `skins`
folder of a data directory works without any plugin.

Install it with `pip install .` from the directory above this one, see example_plugins/README.md.
It is not active until installed (or registered), nothing scans example_plugins/ for plugins.
"""
import os

from changedetectionio.plugin_api import hookimpl


@hookimpl
def register_skins():
    """A directory of `<id>.yml` skins. Called on page renders while a skin is selected, so stay in memory."""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), 'skins')
