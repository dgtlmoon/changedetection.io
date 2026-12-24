"""Issue #5001: processors whose edit form carries the AI fields must show the AI / LLM options.

The edit form of every processor that inherits processor_text_json_diff_form (including
processor plugins) already carries llm_backend_profile / llm_intent / llm_change_summary /
llm_change_summary_mode, but the template hid the section behind a hardcoded allowlist of
processor names — so the AI / LLM tab stayed empty for processor plugin watches.
"""
from changedetectionio.tests.util import set_original_response, delete_all_watches


def test_ai_options_visible_for_processor_with_llm_form(client, live_server, measure_memory_usage, datastore_path):
    from flask import url_for

    datastore = client.application.config.get('DATASTORE')
    set_original_response(datastore_path=datastore_path)
    # A stored model makes llm_configured true, which is the "configured" branch of the section.
    datastore.data['settings']['application']['llm'] = {
        'model': 'gpt-4o-mini',
        'api_key': 'sk-test-dummy',
    }
    try:
        uuid = datastore.add_watch(
            url=url_for('test_endpoint', _external=True),
            extras={'processor': 'text_json_diff', 'paused': True},
        )
        # A processor plugin watch whose plugin module is not importable still renders the edit
        # page with the inherited (LLM-carrying) text_json_diff form — issue #5001's screenshot.
        datastore.data['watching'][uuid]['processor'] = 'custom_plugin_diff'
        res = client.get(url_for("ui.ui_edit.edit_page", uuid=uuid))
        assert res.status_code == 200
        assert b'id="llm-intent-section"' in res.data
        assert b'name="llm_intent"' in res.data
        assert b'name="llm_backend_profile"' in res.data
    finally:
        datastore.data['settings']['application']['llm'] = {}
        delete_all_watches(client)
