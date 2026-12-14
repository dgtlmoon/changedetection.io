from types import SimpleNamespace

import pytest

from changedetectionio.model.Watch import model as BaseWatch
from changedetectionio.notification.handler import render_notification_tokens
from changedetectionio.notification_service import NotificationContextData
from changedetectionio.processors.restock_diff import Watch as RestockWatch


@pytest.fixture
def render_price_change(tmp_path):
    def render(template, processor='restock_diff'):
        data = {'settings': {'application': {'active_base_url': 'https://example.test'}}, 'watching': {}}
        datastore = SimpleNamespace(data=data, get_all_tags_for_watch=lambda uuid: {})
        if processor:
            watch_class = RestockWatch if processor == 'restock_diff' else BaseWatch
            watch = watch_class(
                __datastore=data,
                datastore_path=str(tmp_path),
                default={'processor': processor, 'url': 'https://example.test/item'},
            )
            uuid = watch['uuid']
            data['watching'][uuid] = watch
        else:
            uuid = 'test-notification'
        notification = NotificationContextData(
            uuid=uuid,
            notification_format='html',
            notification_urls=['null://'],
            notification_body=template,
            prev_snapshot='In Stock: True - Price: 10',
            current_snapshot='In Stock: True - Price: 12',
        )
        return render_notification_tokens(notification, datastore)[0]['body']

    return render


def test_restock_notification_defaults_to_line_diff(render_price_change):
    body = render_price_change('{{ diff_clean }}')
    assert body.splitlines() == ['In Stock: True - Price: 10<br>', 'In Stock: True - Price: 12']


def test_restock_notification_can_request_word_diff(render_price_change):
    body = render_price_change('{{ diff_clean(word_diff=true) }}')
    assert body == 'In Stock: True - Price: 1012'


@pytest.mark.parametrize('processor', ['text_json_diff', None])
def test_notification_without_processor_preference_keeps_word_diff(render_price_change, processor):
    body = render_price_change('{{ diff_clean }}', processor)
    assert body == 'In Stock: True - Price: 1012'
