import time

from flask import url_for

from changedetectionio.tests.util import wait_for_all_checks


def test_check_plugin_processor(client, live_server, measure_memory_usage, datastore_path):
    # requires os-int intelligence plugin installed (first basic one we test with)

    # Check the plugin processor shows up in the general "add watch" form on the watch-list overview
    # (the unfiltered processor list). NOTE: not /add-watch-ui - that page is the visual/browser flow
    # and only offers processors with supports_visual_selector; OSINT is a non-visual network-recon
    # processor, so it correctly does NOT appear there.
    res = client.get(url_for("watchlist.index"))
    assert b'OSINT Reconnaissance' in res.data, "Must have the OSINT plugin installed at test time"
    assert b'<input checked id="processor-0" name="processor" type="radio" value="text_json_diff">' in res.data, "But the first text_json_diff processor should always be selected by default in quick watch form"

    res = client.post(
        url_for("ui.ui_views.form_quick_watch_add"),
        data={"url": 'http://127.0.0.1', "tags": '', 'processor': 'osint_recon'},
        follow_redirects=True
    )
    assert b"Watch added" in res.data
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)

    wait_for_all_checks(client)

    res = client.get(
        url_for("ui.ui_preview.preview_page", uuid="first"),
        follow_redirects=True
    )

    assert b'Target: http://127.0.0.1' in res.data
    assert b'DNSKEY Records' in res.data
    wait_for_all_checks(client)


    # Now change it to something that doesnt exist
    uuid = next(iter(live_server.app.config['DATASTORE'].data['watching']))
    live_server.app.config['DATASTORE'].data['watching'][uuid]['processor'] = "now_missing"
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)
    res = client.get(url_for("watchlist.index"))
    assert b"Exception: Processor module" in res.data and b'now_missing' in res.data, f'Should register that the plugin is missing for {uuid}'


def test_plugin_processor_settings_are_shown_as_saved(client, live_server, measure_memory_usage, datastore_path):
    """A processor's own settings (plain processor_config_* fields of its form) come back in the edit
    form as they were saved, not at the form's defaults.
    https://github.com/dgtlmoon/changedetection.io-osint-processor/issues/2"""
    import json
    import os
    import re

    datastore = live_server.app.config['DATASTORE']
    # Paused: this is about the form, nothing has to be scanned
    uuid = datastore.add_watch(url='http://127.0.0.1', extras={'processor': 'osint_recon', 'paused': True})

    def field(html, name):
        """The <input> of a field of the edit form, as it is in the page."""
        found = re.search(r'<input[^>]*\bid="processor_config_%s"[^>]*>' % name, html)
        assert found, f"processor_config_{name} is not in the edit form"
        return found.group(0)

    # Never saved: the defaults of the form, most checks are on
    html = client.get(url_for("ui.ui_edit.edit_page", uuid=uuid)).data.decode()
    assert 'checked' in field(html, 'enable_dns')
    assert 'checked' in field(html, 'enable_tls')
    assert 'checked' not in field(html, 'enable_portscan')

    # Save with only DNS and the port scan on (a checkbox that is off is not sent), and other values than the defaults
    res = client.post(
        url_for("ui.ui_edit.edit_page", uuid=uuid),
        data={"url": 'http://127.0.0.1', "tags": "", "headers": "", 'fetch_backend': "html_requests", "time_between_check_use_default": "y",
              "processor_config_enable_dns": "y",
              "processor_config_enable_portscan": "y",
              "processor_config_scan_mode": "parallel",
              "processor_config_dns_server": "9.9.9.9",
              "processor_config_whois_expire_warning_days": "14",
              "processor_config_tls_expire_warning_days": "3"},
        follow_redirects=True
    )
    assert b"Updated watch." in res.data

    with open(os.path.join(datastore.data['watching'][uuid].data_dir, 'osint_recon.json')) as f:
        saved = json.load(f)
    assert saved['enable_dns'] is True and saved['enable_portscan'] is True
    assert saved['enable_tls'] is False and saved['enable_whois'] is False
    assert saved['dns_server'] == '9.9.9.9' and saved['whois_expire_warning_days'] == 14

    # As after a restart: these settings are in osint_recon.json only, never in the watch's own file. Until
    # then the watch still has them in memory from the save above, which is what hid the bug in one session.
    watch = datastore.data['watching'][uuid]
    in_memory = [k for k in watch.keys() if k.startswith('processor_config_')]
    for k in in_memory:
        del watch[k]

    # The edit form shows what was saved
    html = client.get(url_for("ui.ui_edit.edit_page", uuid=uuid)).data.decode()
    for name in ('enable_dns', 'enable_portscan'):
        assert 'checked' in field(html, name), f"{name} was saved on"
    for name in ('enable_whois', 'enable_http', 'enable_tls', 'enable_traceroute', 'enable_bgp', 'enable_email_security', 'enable_ssh'):
        assert 'checked' not in field(html, name), f"{name} was saved off, the form shows its default"
    assert 'value="9.9.9.9"' in field(html, 'dns_server')
    assert 'value="14"' in field(html, 'whois_expire_warning_days')
    assert re.search(r'<input checked[^>]*name="processor_config_scan_mode"[^>]*value="parallel"', html), "scan mode was saved as parallel"

    # Saving that form again without touching it changes nothing: what is off stays off
    res = client.post(
        url_for("ui.ui_edit.edit_page", uuid=uuid),
        data={"url": 'http://127.0.0.1', "tags": "", "headers": "", 'fetch_backend': "html_requests", "time_between_check_use_default": "y",
              **{f"processor_config_{name}": "y" for name in ('enable_dns', 'enable_portscan') if 'checked' in field(html, name)},
              "processor_config_scan_mode": "parallel", "processor_config_dns_server": "9.9.9.9",
              "processor_config_whois_expire_warning_days": "14", "processor_config_tls_expire_warning_days": "3"},
        follow_redirects=True
    )
    assert b"Updated watch." in res.data
    with open(os.path.join(datastore.data['watching'][uuid].data_dir, 'osint_recon.json')) as f:
        assert json.load(f) == saved

    datastore.delete(uuid)
