"""Compare public feed records without comparing poll times or search rankings."""
import json
from urllib.parse import parse_qsl, urlencode, urlsplit

from flask_babel import lazy_gettext as _l

from changedetectionio.content_fetchers.exceptions import PageUnloadable, UrlFetchFailed
from changedetectionio.content_fetchers.requests import fetcher as HttpFetcher


INPUTS = {'instagram-posts': ('target',), 'linkedin-jobs': ('keywords', 'location')}
FIELDS = {
    'instagram-posts': ('profile', 'likes', 'comments'),
    'linkedin-jobs': ('title', 'employer', 'location', 'salary'),
}


def feed_request(url):
    parts = urlsplit(url)
    product = parts.path.split('/')[-1]
    if (parts.scheme != 'https' or parts.netloc != 'tools.tensorust.com'
            or product not in INPUTS or parts.path != '/research-feeds/' + product):
        raise ValueError('Use a Tensorust public Instagram or LinkedIn job feed URL.')

    query = {}
    for key, value in parse_qsl(parts.query, keep_blank_values=True, max_num_fields=8):
        if key in ('channel', 'format'):
            continue
        if key not in INPUTS[product] or key in query or not value.strip():
            raise ValueError('Unexpected, repeated or empty feed parameter.')
        query[key] = value
    if query.keys() != set(INPUTS[product]):
        raise ValueError('Missing required feed parameter.')

    query.update(format='json', channel='changedetection')
    return product, 'https://tools.tensorust.com' + parts.path + '?' + urlencode(query)


def stable_records(product, payload):
    if (not isinstance(payload, dict) or payload.get('product') != product
            or not isinstance(payload.get('items'), list)):
        raise ValueError('Invalid Tensorust feed response.')

    records = {}
    for item in payload['items']:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not item['id']:
            raise ValueError('Invalid feed item.')
        if item['id'] in records or not isinstance(item.get('url'), str):
            raise ValueError('Duplicate feed item or missing link.')
        records[item['id']] = {key: item.get(key) for key in ('url', 'published_at') + FIELDS[product]}

    return json.dumps(records, sort_keys=True, indent=2, ensure_ascii=False)


class fetcher(HttpFetcher):
    fetcher_description = _l('Tensorust public feed (Instagram posts or LinkedIn jobs)')
    supports_pdf = False

    def _run_sync(self, url, timeout, request_method=None, request_body=None, **kwargs):
        if (request_method or 'GET').upper() != 'GET' or request_body or kwargs.get('is_binary'):
            raise PageUnloadable(url=url, message='Tensorust feeds support only public GET requests.')

        try:
            product, endpoint = feed_request(url)
            # Use the normal URL/address checks and operator proxy. Never forward
            # watch credentials, custom headers or a body to a public feed.
            response = self.fetch_url_sync(endpoint, url, {'Accept': 'application/json'},
                                           timeout or 30, max_bytes=256 * 1024)
            if response.status_code != 200 or response.url != endpoint:
                raise PageUnloadable(url=url, status_code=response.status_code,
                                     message='Public feed unavailable or redirected.')
            self.content = stable_records(product, json.loads(response.content))
        except (ValueError, UrlFetchFailed) as error:
            raise PageUnloadable(url=url, message=str(error)) from error

        self.status_code = response.status_code
        self.headers = {'content-type': 'application/json; charset=utf-8'}
        self.raw_content = self.content.encode('utf-8')
