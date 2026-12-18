#!/usr/bin/env python3
"""#4993 - a restock price of 0.00 is a real price. It has to reach the snapshot, and a move
between zero and a non-zero price has to be reported like any other price change."""

from flask import url_for

from ..util import wait_for_all_checks
from .test_restock import set_price_response


def _first_watch(datastore):
    uuid = next(iter(datastore.data['watching']))
    return uuid, datastore.data['watching'][uuid]


def test_restock_price_zero_is_kept_and_reported(
    client, live_server, measure_memory_usage, datastore_path
):
    set_price_response(datastore_path=datastore_path, price="10.00")

    test_url = url_for('test_endpoint', _external=True)
    client.post(
        url_for("ui.ui_views.form_quick_watch_add"),
        data={
            "url": test_url,
            "tags": '',
            'processor': 'restock_diff',
            'fetch_backend': 'html_requests',
        },
        follow_redirects=True,
    )
    wait_for_all_checks(client)

    datastore = client.application.config.get('DATASTORE')
    uuid, watch = _first_watch(datastore)
    assert watch['restock']['price'] == 10.0
    history_before = len(watch.history)

    # The price drops to zero - still a change, and the price must be stored and shown
    set_price_response(datastore_path=datastore_path, price="0.00")
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)

    uuid, watch = _first_watch(datastore)
    assert watch['restock']['price'] == 0.0, "A price of 0.00 must be kept on the watch"
    assert len(watch.history) == history_before + 1, (
        "A change to a price of 0.00 must be recorded in the history"
    )

    latest_snapshot = watch.get_history_snapshot(timestamp=sorted(watch.history.keys())[-1])
    assert 'Price: 0.0' in latest_snapshot, (
        f"The snapshot must carry the free price, got {latest_snapshot!r}"
    )

    # And back up from zero to a normal price - that change has to be reported as well
    set_price_response(datastore_path=datastore_path, price="10.00", nonce='back again')
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)

    uuid, watch = _first_watch(datastore)
    assert watch['restock']['price'] == 10.0
    assert len(watch.history) == history_before + 2, (
        "A change away from a price of 0.00 must be recorded in the history"
    )
