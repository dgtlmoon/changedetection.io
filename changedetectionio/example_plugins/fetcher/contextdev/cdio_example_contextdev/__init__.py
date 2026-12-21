"""Example plugin - fetch fresh HTML for selected public pages with Context.dev."""

from changedetectionio.plugin_api import hookimpl

FETCHER_NAME = 'html_contextdev'


@hookimpl
def register_content_fetcher():
    from .fetcher import ContextFetcher

    return FETCHER_NAME, ContextFetcher
