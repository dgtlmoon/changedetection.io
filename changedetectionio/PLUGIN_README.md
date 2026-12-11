# Creating Plugins for changedetection.io

**Looking for a plugin to install?** The plugins that are available, with what each one does and how to
install it, are at [changedetection.io/plugins](https://changedetection.io/plugins).

This document is for writing one. A plugin extends changedetection.io: a new kind of monitor (a
processor), another way to fetch a page (a fetcher), more conditions, or more in the interface.

## Installing a plugin

A plugin is a Python package. Install it into the environment that runs changedetection.io:

```bash
pip install changedetection.io-osint-processor
```

or with Docker, name it in `EXTRA_PACKAGES` and the image installs it when it starts:

```yaml
environment:
  - EXTRA_PACKAGES=changedetection.io-osint-processor
```

Then restart changedetection.io. **Settings > Info** lists the plugins that are active.

## Writing a plugin

A plugin implements one or more hooks. All of them, with what each is given and what it returns, are in
[`pluggy_interface.py`](pluggy_interface.py). Some of them:

| Hook | What it adds |
|---|---|
| `register_processor` | A new kind of monitor |
| `register_content_fetcher` | Another way to fetch a page |
| `register_operators`, `register_field_choices` | Operators and fields for the conditions of a watch |
| `plugin_settings_tab` | A tab in Settings |
| `register_blueprints`, `register_sidebar_items` | Pages of its own in the app, and links to them |
| `ui_edit_stats_extras` | Content in the Stats tab of a watch (the example below) |

changedetection.io finds an installed plugin by its entry point in the group `changedetectionio`:

```python
# setup.py
setup(
    name='changedetection.io-my-plugin',
    packages=find_packages(),
    entry_points={
        'changedetectionio': [
            'my_plugin = my_plugin.plugin',
        ],
    },
)
```

and the module it names implements the hooks:

```python
# my_plugin/plugin.py
from changedetectionio.pluggy_interface import hookimpl

@hookimpl
def ui_edit_stats_extras(watch):
    return "<p>Hello from my plugin</p>"
```

The [OSINT processor](https://github.com/dgtlmoon/changedetection.io-osint-processor) is a complete
plugin to read, with tests against the newest changedetection.io and the release to PyPI set up.

## Getting your plugin listed

Publish it on pypi.org, then add it to the list at
[changedetection.io-awesome-plugins](https://github.com/dgtlmoon/changedetection.io-awesome-plugins)
with a pull request ([how](https://github.com/dgtlmoon/changedetection.io-awesome-plugins/blob/master/CONTRIBUTING.md)).
Once merged it is shown at [changedetection.io/plugins](https://changedetection.io/plugins), with a page of
its own.

## Plugin Types

### UI Stats Tab Plugins

These plugins can add content to the Stats tab in the Edit page. This is useful for adding custom statistics or visualizations about a watch.

#### Creating a UI Stats Tab Plugin

1. Create a Python file in a directory that will be loaded by the plugin system.

2. Use the `global_hookimpl` decorator to implement the `ui_edit_stats_extras` hook:

```python
import pluggy
from loguru import logger

global_hookimpl = pluggy.HookimplMarker("changedetectionio")

@global_hookimpl
def ui_edit_stats_extras(watch):
    """Add custom content to the stats tab"""
    # Calculate or retrieve your stats
    my_stat = calculate_something(watch)
    
    # Return HTML content as a string
    html = f"""
    <div class="my-plugin-stats">
        <h4>My Plugin Statistics</h4>
        <p>My statistic: {my_stat}</p>
    </div>
    """
    return html
```

3. The HTML you return will be included in the Stats tab.

## Plugin Loading

Plugins can be loaded from:

1. Built-in plugin directories in the codebase
2. External packages using setuptools entry points

To add a new plugin directory, modify the `plugin_dirs` dictionary in `pluggy_interface.py`.

## Example Plugin

Here's a simple example of a plugin that adds a word count statistic to the Stats tab:

```python
import pluggy
from loguru import logger

global_hookimpl = pluggy.HookimplMarker("changedetectionio")

def count_words_in_history(watch):
    """Count words in the latest snapshot"""
    try:
        if not watch.history.keys():
            return 0
            
        latest_key = list(watch.history.keys())[-1]
        latest_content = watch.get_history_snapshot(timestamp=latest_key)
        return len(latest_content.split())
    except Exception as e:
        logger.error(f"Error counting words: {str(e)}")
        return 0

@global_hookimpl
def ui_edit_stats_extras(watch):
    """Add word count to the Stats tab"""
    word_count = count_words_in_history(watch)
    
    html = f"""
    <div class="word-count-stats">
        <h4>Content Analysis</h4>
        <table class="pure-table">
            <tbody>
                <tr>
                    <td>Word count (latest snapshot)</td>
                    <td>{word_count}</td>
                </tr>
            </tbody>
        </table>
    </div>
    """
    return html
```

## Testing Your Plugin

1. Place your plugin in one of the directories scanned by the plugin system
2. Restart changedetection.io
3. Go to the Edit page of a watch and check the Stats tab to see your content