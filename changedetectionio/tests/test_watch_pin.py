"""Pinned watches stay at the top of the watch list, whatever it is sorted by (#4855)."""
import json
import os
import re

from flask import url_for

from .util import wait_for_all_checks


def _order(client, **args):
    """The uuids of the watch list's rows, top to bottom."""
    res = client.get(url_for("watchlist.index", **args))
    assert res.status_code == 200
    return re.findall(r'<tr id="([0-9a-f-]{36})"', res.data.decode())


def _row(client, uuid):
    html = client.get(url_for("watchlist.index")).data.decode()
    return re.search(r'<tr id="%s"[^>]*class="([^"]*)"' % uuid, html).group(1).split()


def test_pinned_watches_are_first(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    base = url_for('test_endpoint', _external=True)
    a = datastore.add_watch(url=base + '?n=a', extras={'title': 'aaa', 'paused': True})
    b = datastore.add_watch(url=base + '?n=b', extras={'title': 'bbb', 'paused': True})
    c = datastore.add_watch(url=base + '?n=c', extras={'title': 'ccc', 'paused': True})

    # A watch that is not pinned does not carry the key at all
    assert 'pinned' not in datastore.data['watching'][c]
    assert _order(client, sort='label', order='desc') == [a, b, c]
    assert _order(client, sort='label', order='asc') == [c, b, a]

    # Pin the one that sorts last
    res = client.post(url_for("watchlist.toggle", op='pin', uuid=c), follow_redirects=True)
    assert res.status_code == 200
    assert datastore.data['watching'][c]['pinned'] is True
    assert datastore.data['watching'][c].is_pinned
    assert _order(client, sort='label', order='desc') == [c, a, b]
    assert _order(client, sort='label', order='asc') == [c, b, a]
    assert 'pinned' in _row(client, c) and 'pinned-first' in _row(client, c)
    assert 'pinned' not in _row(client, a)

    # Two pinned: they keep the list's order between themselves, and so do the rest
    client.post(url_for("watchlist.toggle", op='pin', uuid=a))
    assert _order(client, sort='label', order='desc') == [a, c, b]
    assert _order(client, sort='label', order='asc') == [c, a, b]

    # It is saved with the watch
    with open(os.path.join(datastore_path, c, 'watch.json')) as f:
        assert json.load(f)['pinned'] is True

    # Unpin: back in its place, and the key is gone again, from the file too
    client.post(url_for("watchlist.toggle", op='pin', uuid=c))
    client.post(url_for("watchlist.toggle", op='pin', uuid=a))
    assert 'pinned' not in datastore.data['watching'][c]
    with open(os.path.join(datastore_path, c, 'watch.json')) as f:
        assert 'pinned' not in json.load(f)
    assert _order(client, sort='label', order='desc') == [a, b, c]

    for uuid in (a, b, c):
        datastore.delete(uuid)


def test_new_watches_pinned_until_first_check(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    assert not datastore.data['settings']['application']['ui'].get('pin_new_until_checked'), "off unless switched on"
    base = url_for('test_endpoint', _external=True)

    checked = datastore.add_watch(url=base + '?n=checked', extras={'title': 'aaa'})
    client.get(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)
    new = datastore.add_watch(url=base + '?n=new', extras={'title': 'zzz', 'paused': True})

    try:
        # Off: a new one is wherever the sort puts it
        assert _order(client, sort='label', order='desc') == [checked, new]
        assert not datastore.data['watching'][new].is_pinned

        # On, from Settings
        res = client.post(
            url_for("settings.settings_page"),
            data={
                "application-ui-pin_new_until_checked": "y",
                "application-empty_pages_are_a_change": "",
                "requests-time_between_check-minutes": 180,
                "application-fetch_backend": "html_requests",
            },
            follow_redirects=True,
        )
        assert b'Settings updated' in res.data
        assert datastore.data['settings']['application']['ui']['pin_new_until_checked'] is True
        assert _order(client, sort='label', order='desc') == [new, checked]
        row = _row(client, new)
        # First, but not shown as pinned by hand, and nothing is written to the watch
        assert 'pinned-first' in row and 'pinned' not in row
        assert 'pinned' not in datastore.data['watching'][new]

        # Checked once: where the sort puts it
        datastore.data['watching'][new]['paused'] = False
        client.get(url_for("ui.form_watch_checknow"), follow_redirects=True)
        wait_for_all_checks(client)
        assert datastore.data['watching'][new]['last_checked']
        assert _order(client, sort='label', order='desc') == [checked, new]
    finally:
        datastore.data['settings']['application']['ui']['pin_new_until_checked'] = False
        datastore.delete(checked)
        datastore.delete(new)


def test_pin_through_the_api(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    api_key = datastore.data['settings']['application'].get('api_access_token')
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True})

    res = client.put(url_for("watch", uuid=uuid), headers={'x-api-key': api_key, 'content-type': 'application/json'},
                     data=json.dumps({'pinned': True}))
    assert res.status_code == 200, res.data
    assert datastore.data['watching'][uuid].is_pinned
    res = client.get(url_for("watch", uuid=uuid), headers={'x-api-key': api_key})
    assert res.json.get('pinned') is True

    datastore.delete(uuid)


def test_pin_many_at_once_and_from_the_edit_page(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    base = url_for('test_endpoint', _external=True)
    a = datastore.add_watch(url=base + '?n=a', extras={'title': 'aaa', 'paused': True})
    b = datastore.add_watch(url=base + '?n=b', extras={'title': 'bbb', 'paused': True})
    c = datastore.add_watch(url=base + '?n=c', extras={'title': 'ccc', 'paused': True})

    # The ticked ones, from the list's bar
    res = client.post(url_for("ui.form_watch_list_checkbox_operations"), data={"op": "pin", "uuids": [b, c]}, follow_redirects=True)
    assert b'2 watches pinned' in res.data
    assert _order(client, sort='label', order='desc') == [b, c, a]
    # Again: nothing left to pin
    res = client.post(url_for("ui.form_watch_list_checkbox_operations"), data={"op": "pin", "uuids": [b, c]}, follow_redirects=True)
    assert b'0 watches pinned' in res.data
    res = client.post(url_for("ui.form_watch_list_checkbox_operations"), data={"op": "unpin", "uuids": [a, b, c]}, follow_redirects=True)
    assert b'2 watches unpinned' in res.data
    assert all('pinned' not in datastore.data['watching'][u] for u in (a, b, c))

    # The edit page: its pin is saved with the form, ticked or not
    page = client.get(url_for("ui.ui_edit.edit_page", uuid=a)).data.decode()
    assert 'name="pinned"' in page and not re.search(r'name="pinned"[^>]*checked', page)
    form = {"url": base + '?n=a', "title": "aaa", "fetch_backend": "html_requests", "time_between_check_use_default": "y"}
    res = client.post(url_for("ui.ui_edit.edit_page", uuid=a), data={**form, "pinned": "y"}, follow_redirects=True)
    assert b"Updated watch." in res.data
    assert datastore.data['watching'][a]['pinned'] is True
    assert re.search(r'name="pinned"[^>]*checked', client.get(url_for("ui.ui_edit.edit_page", uuid=a)).data.decode())
    assert _order(client, sort='label', order='desc')[0] == a

    res = client.post(url_for("ui.ui_edit.edit_page", uuid=a), data=form, follow_redirects=True)
    assert b"Updated watch." in res.data
    assert 'pinned' not in datastore.data['watching'][a]

    for uuid in (a, b, c):
        datastore.delete(uuid)
