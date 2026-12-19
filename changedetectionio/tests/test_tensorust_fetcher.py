import json
from types import SimpleNamespace

import pytest

from changedetectionio.content_fetchers import html_tensorust
from changedetectionio.content_fetchers.exceptions import PageUnloadable
from changedetectionio.content_fetchers.tensorust import feed_request, stable_records


FEED = 'https://tools.tensorust.com/research-feeds/'


def test_watch_skips_ranking_and_timestamp_noise():
    first = {'id': 'a', 'url': 'post-a', 'likes': 0, 'comments': None}
    second = {'id': 'b', 'url': 'post-b', 'likes': 7}
    data = {'product': 'instagram-posts', 'items': [first, second]}
    before = stable_records('instagram-posts', data)
    data['items'] = [dict(second, sample_id='new'), dict(first, observed_at='now')]
    assert stable_records('instagram-posts', data) == before
    data['items'][1]['comments'] = 0
    assert stable_records('instagram-posts', data) != before


def test_job_watch_limits_inputs_and_keeps_pay_changes(monkeypatch):
    watch = html_tensorust()
    calls = []

    def fetch(endpoint, original, headers, timeout, max_bytes):
        calls.append((endpoint, headers))
        job = {'id': 'a', 'url': 'listing', 'salary': 'USD 70k'}
        data = {'product': 'linkedin-jobs', 'items': [job]}
        return SimpleNamespace(url=endpoint, status_code=200, content=json.dumps(data).encode())

    monkeypatch.setattr(watch, 'fetch_url_sync', fetch)
    watch._run_sync(url=FEED + 'linkedin-jobs?keywords=C%2B%2B&location=New+York&format=rss',
                    timeout=10, request_headers={'Cookie': 'unrelated'})
    assert calls == [(FEED + 'linkedin-jobs?keywords=C%2B%2B&location=New+York&format=json&channel=changedetection',
                      {'Accept': 'application/json'})]
    assert json.loads(watch.raw_content)['a']['salary'] == 'USD 70k'


@pytest.mark.parametrize('url', [
    'https://example.org/research-feeds/instagram-posts?target=nasa',
    FEED + 'instagram-posts?target=a&target=b',
    FEED + 'instagram-posts?target=a&secret=unrelated',
    FEED + 'linkedin-jobs?keywords=developer',
])
def test_invalid_inputs_fail_before_fetch(url):
    with pytest.raises(ValueError):
        feed_request(url)
    with pytest.raises(PageUnloadable):
        html_tensorust()._run_sync(url=url, timeout=10)
