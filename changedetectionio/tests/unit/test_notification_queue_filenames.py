#!/usr/bin/env python3
"""The file queue tells a notification's file and its screenshot's file apart, and which belong together, by
their names alone: the patterns for the two have to agree.

Run: python3 -m pytest changedetectionio/tests/unit/test_notification_queue_filenames.py
"""
import pytest

from changedetectionio.notification_delivery.FileQueued import (FILENAME_RE, ID_RE, SCREENSHOT_EXTENSIONS, SCREENSHOT_RE,
                                                                _screenshot_prefix)

WATCHES = ('4f0c2b1e-8a3d-4c5e-9f10-1a2b3c4d5e6f', 'none')
TYPES = ('json', 'mailtos', 'discord', 'a', 'x' * 40)
STATES = ('a0.t1795952000', 'a3.s1795952000', 'a1.h1795952000', 'a9999.t1')


def _filenames():
    for watch in WATCHES:
        for service in TYPES:
            for state in STATES:
                for index in (1, 12, 9999):
                    yield f"1795952000000000000-{index}-{service}-{watch}-ab12cd34.{state}.json"


@pytest.mark.parametrize('filename', list(_filenames()))
def test_screenshot_name_made_for_a_notification_is_found_again(filename):
    parsed = FILENAME_RE.match(filename)
    assert parsed, filename
    assert ID_RE.match(parsed.group('id'))
    prefix = _screenshot_prefix(parsed)
    for extension in SCREENSHOT_EXTENSIONS:
        screenshot = SCREENSHOT_RE.match(prefix + extension)
        assert screenshot, f"{prefix + extension} is the screenshot of {filename}, and is not seen as a screenshot"
        # What the startup sweep compares: not the same means the screenshot is removed as belonging to nothing
        assert screenshot.group('prefix') == prefix
        assert screenshot.group('extension') == extension
        # And the parts are the notification's own
        for part in ('ns', 'index', 'type', 'watch'):
            assert screenshot.group(part) == parsed.group(part)
        # A screenshot is never taken for a notification
        assert not FILENAME_RE.match(prefix + extension)


@pytest.mark.parametrize('filename', list(_filenames()))
def test_notification_is_never_taken_for_a_screenshot(filename):
    assert not SCREENSHOT_RE.match(filename)
    assert not SCREENSHOT_RE.match(filename + '.tmp')


def test_other_files_in_the_directories_are_neither():
    prefix = f"1795952000000000000-1-json-{WATCHES[0]}-screenshot"
    for name in ('.seen', 'notifications.log', '.DS_Store', prefix, prefix + '.png.tmp', prefix + '.gif', prefix + '.PNG',
                 '._' + prefix + '.png', prefix + 'x.png', prefix.replace('-screenshot', '-screenshots') + '.png'):
        assert not SCREENSHOT_RE.match(name), name
        assert not FILENAME_RE.match(name), name


def test_every_screenshot_extension_starts_with_a_dot():
    # _screenshot_prefix() + extension is the whole name
    assert SCREENSHOT_EXTENSIONS and all(extension.startswith('.') and extension == extension.lower() for extension in SCREENSHOT_EXTENSIONS)
