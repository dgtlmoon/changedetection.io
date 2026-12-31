"""
xpath_filter() must not leave garbage behind that takes the cyclic gc a long time to free.

elementpath.select() wraps every element of the document in its own node tree, which holds
reference cycles, so it is freed by the next gc pass rather than when xpath_filter() returns.
xpath_filter() used to call tree.clear() in its finally: block. That detached <head>/<body>
from the document while elementpath still held a proxy for every element. Freeing a proxy
of a detached node makes lxml scan the subtree, in document order, up to the first live
proxy; the gc frees elementpath's proxies in roughly document order, so that is O(n^2).

The collection that followed - run in whatever thread allocated next, holding the GIL - took
~15s on a ~5MB browser-rendered page (~30s reported on arm64), freezing the UI, Socket.IO and
every other worker, against ~0.05s when the document is left attached.
"""
import gc
import time

from changedetectionio import html_tools


def _large_page(sections=300, items=50):
    """~1.8MB, ~61k elements. The old clear() made collecting this take ~16s, it takes ~0.1s now."""
    parts = ['<html><head><title>big</title></head><body><main>']
    for s in range(sections):
        parts.append(f'<div class="sec" id="s{s}"><section><section>')
        for i in range(items):
            parts.append(f'<div class="item" data-x="{s}-{i}"><span>Item {s}/{i}</span>'
                         f'<a href="/p/{s}/{i}">link</a><p>Some descriptive text {i}</p></div>')
        parts.append('</section></section></div>')
    parts.append('</main></body></html>')
    return ''.join(parts)


def test_gc_after_xpath_filter_on_large_document_is_fast():
    content = _large_page()
    xpath = '/html/body/main/div[2]/section/section/div[3]'

    gc.collect()
    # Keep the automatic gc out of the way, so the whole cost lands in the collect we time
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        started = time.perf_counter()
        result = html_tools.xpath_filter(xpath, content)
        filter_seconds = time.perf_counter() - started

        started = time.perf_counter()
        freed = gc.collect()
        gc_seconds = time.perf_counter() - started
    finally:
        if gc_was_enabled:
            gc.enable()

    assert 'Item 1/2' in result and 'Item 1/3' not in result
    # Sanity check that this really produced elementpath's cyclic node tree to collect (~228k
    # objects with elementpath 5.1.4). Also fails if the pause was moved INTO xpath_filter() by
    # collecting there, which would leave nothing for the collect timed here.
    assert freed > 50_000, (f"Expected elementpath's node tree to be left for the gc, freed only {freed} "
                            f"(the filter itself took {filter_seconds:.2f}s)")
    assert gc_seconds < 2, (f"gc.collect() after xpath_filter() took {gc_seconds:.2f}s "
                            f"(the filter itself {filter_seconds:.2f}s) - is the lxml tree being "
                            f"clear()ed while elementpath still holds proxies to its elements?")


def test_xpath_filter_output_matches_xpath1_filter_on_large_document():
    """The elementpath path (now without clear()) and lxml's XPath agree on a large page."""
    content = _large_page(sections=20)
    xpath = '/html/body/main/div[2]/section/section/div[3]'
    assert html_tools.xpath_filter(xpath, content) == html_tools.xpath1_filter(xpath, content)
