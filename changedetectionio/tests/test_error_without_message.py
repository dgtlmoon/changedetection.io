from flask import url_for

from changedetectionio.tests.util import wait_for_all_checks, set_original_response, delete_all_watches


def test_error_without_a_message_shows_its_type(client, live_server, measure_memory_usage, datastore_path, monkeypatch):
    """It was only "Exception: ", which says nothing about what went wrong"""
    from changedetectionio import html_tools

    def fails(*args, **kwargs):
        raise AssertionError()

    monkeypatch.setattr(html_tools, 'xpath_filter', fails)
    set_original_response(datastore_path=datastore_path)

    uuid = client.application.config.get('DATASTORE').add_watch(
        url=url_for('test_endpoint', _external=True), extras={'include_filters': ['//body']})
    client.get(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)

    watch = live_server.app.config['DATASTORE'].data['watching'][uuid]
    assert watch['last_error'] == 'Exception: AssertionError'
    delete_all_watches(client)
