#!/usr/bin/env python3

import os
from flask import url_for
from ..util import live_server_setup, wait_for_all_checks

# def test_setup(client, live_server, measure_memory_usage, datastore_path):
   #  live_server_setup(live_server) # Setup on conftest per function


# Add a site in paused mode, add an invalid filter, we should still have visual selector data ready
def test_visual_selector_content_ready(client, live_server, measure_memory_usage, datastore_path):

    import os
    import json

    assert os.getenv('PLAYWRIGHT_DRIVER_URL'), "Needs PLAYWRIGHT_DRIVER_URL set for this test"

    # Add our URL to the import page, because the docker container (playwright/selenium) wont be able to connect to our usual test url
    test_url = url_for('test_interactive_html_endpoint', _external=True)
    test_url = test_url.replace('localhost.localdomain', 'cdio')
    test_url = test_url.replace('localhost', 'cdio')

    res = client.post(
        url_for("ui.ui_views.form_quick_watch_add"),
        data={"url": test_url, "tags": '', 'edit_and_watch_submit_button': 'Edit > Watch'},
        follow_redirects=True
    )
    assert b"Watch added in Paused state, saving will unpause" in res.data
    uuid = next(iter(live_server.app.config['DATASTORE'].data['watching']))
    res = client.post(
        url_for("ui.ui_edit.edit_page", uuid=uuid, unpause_on_save=1),
        data={
            "url": test_url,
            "tags": "",
            # For now, cookies doesnt work in headers because it must be a full cookiejar object
            'headers': "testheader: yes\buser-agent: MyCustomAgent",
            'fetch_backend': "html_webdriver",
            "time_between_check_use_default": "y",
        },
        follow_redirects=True
    )
    assert b"unpaused" in res.data
    wait_for_all_checks(client)


    assert live_server.app.config['DATASTORE'].data['watching'][uuid].history_n >= 1, "Watch history had atleast 1 (everything fetched OK)"

    res = client.get(
        url_for("ui.ui_preview.preview_page", uuid=uuid),
        follow_redirects=True
    )
    assert b"testheader: yes" in res.data
    assert b"user-agent: mycustomagent" in res.data


    assert os.path.isfile(os.path.join(datastore_path, uuid, 'last-screenshot.png')), "last-screenshot.png should exist"
    assert os.path.isfile(os.path.join(datastore_path, uuid, 'elements.deflate')), "xpath elements.deflate data should exist"

    # Open it and see if it roughly looks correct
    with open(os.path.join(datastore_path, uuid, 'elements.deflate'), 'rb') as f:
        import zlib
        compressed_data = f.read()
        decompressed_data = zlib.decompress(compressed_data)
        # See if any error was thrown
        json_data = json.loads(decompressed_data.decode('utf-8'))

    # Attempt to fetch it via the web hook that the browser would use
    res = client.get(url_for('static_content', group='visual_selector_data', filename=uuid))
    decompressed_data = zlib.decompress(res.data)
    json_data = json.loads(decompressed_data.decode('utf-8'))
    
    assert res.mimetype == 'application/json'
    assert res.status_code == 200


    # Some options should be enabled
    # @todo - in the future, the visibility should be toggled by JS from the request type setting
    res = client.get(
        url_for("ui.ui_edit.edit_page", uuid="first"),
        follow_redirects=True
    )
    assert b'notification_screenshot' in res.data
    client.post(
        url_for("ui.form_delete", uuid="all"),
        follow_redirects=True
    )

def test_basic_browserstep(client, live_server, measure_memory_usage, datastore_path):


    test_url = url_for('test_interactive_html_endpoint', _external=True)
    test_url = test_url.replace('localhost.localdomain', 'cdio')
    test_url = test_url.replace('localhost', 'cdio')

    res = client.post(
        url_for("ui.ui_views.form_quick_watch_add"),
        data={"url": test_url, "tags": '', 'edit_and_watch_submit_button': 'Edit > Watch'},
        follow_redirects=True
    )

    assert b"Watch added in Paused state, saving will unpause" in res.data

    res = client.post(
        url_for("ui.ui_edit.edit_page", uuid="first", unpause_on_save=1),
        data={
            "url": test_url,
            "tags": "",
            'fetch_backend': "html_webdriver",
            'browser_steps-5-operation': 'Enter text in field',
            'browser_steps-5-selector': '#test-input-text',
            # Should get set to the actual text (jinja2 rendered)
            'browser_steps-5-optional_value': "Hello-Jinja2-{% now  'Europe/Berlin', '%Y-%m-%d' %}",
            'browser_steps-8-operation': 'Click element',
            'browser_steps-8-selector': "{% if true %}button[name=test-button]{% endif %}",
            'browser_steps-8-optional_value': '',
            # For now, cookies doesnt work in headers because it must be a full cookiejar object
            'headers': "testheader: yes\buser-agent: MyCustomAgent",
            "time_between_check_use_default": "y",
        },
        follow_redirects=True
    )
    assert b"unpaused" in res.data

    wait_for_all_checks(client)
    uuid = next(iter(live_server.app.config['DATASTORE'].data['watching']))

    # 3874 - should have tidied up any blanks
    watch = live_server.app.config['DATASTORE'].data['watching'][uuid]
    assert watch['browser_steps'][0].get('operation') == 'Enter text in field'
    assert watch['browser_steps'][1].get('selector') == "{% if true %}button[name=test-button]{% endif %}"


    # This part actually needs the browser, before this we are just testing data
    assert os.getenv('PLAYWRIGHT_DRIVER_URL'), "Needs PLAYWRIGHT_DRIVER_URL set for this test"
    assert live_server.app.config['DATASTORE'].data['watching'][uuid].history_n >= 1, "Watch history had atleast 1 (everything fetched OK)"

    assert b"This text should be removed" not in res.data

    # Check HTML conversion detected and workd
    res = client.get(
        url_for("ui.ui_preview.preview_page", uuid=uuid),
        follow_redirects=True
    )
    assert b"This text should be removed" not in res.data
    assert b"I smell JavaScript because the button was pressed" in res.data

    assert b'Hello-Jinja2-20' in res.data

    assert b"testheader: yes" in res.data
    assert b"user-agent: mycustomagent" in res.data

def test_non_200_errors_report_browsersteps(client, live_server, measure_memory_usage, datastore_path):

    four_o_four_url =  url_for('test_endpoint', status_code=404, _external=True)
    four_o_four_url = four_o_four_url.replace('localhost.localdomain', 'cdio')
    four_o_four_url = four_o_four_url.replace('localhost', 'cdio')

    res = client.post(
        url_for("ui.ui_views.form_quick_watch_add"),
        data={"url": four_o_four_url, "tags": '', 'edit_and_watch_submit_button': 'Edit > Watch'},
        follow_redirects=True
    )

    assert b"Watch added in Paused state, saving will unpause" in res.data
    assert os.getenv('PLAYWRIGHT_DRIVER_URL'), "Needs PLAYWRIGHT_DRIVER_URL set for this test"

    uuid = next(iter(live_server.app.config['DATASTORE'].data['watching']))

    # now test for 404 errors
    res = client.post(
        url_for("ui.ui_edit.edit_page", uuid=uuid, unpause_on_save=1),
        data={
              "url": four_o_four_url,
              "tags": "",
              'fetch_backend': "html_webdriver",
              'browser_steps-0-operation': 'Click element',
              'browser_steps-0-selector': 'button[name=test-button]',
              'browser_steps-0-optional_value': '',
              "time_between_check_use_default": "y"
        },
        follow_redirects=True
    )
    assert b"unpaused" in res.data

    wait_for_all_checks(client)

    res = client.get(url_for("watchlist.index"))

    assert b'Error - 404' in res.data

    client.post(
        url_for("ui.form_delete", uuid="all"),
        follow_redirects=True
    )

def test_browsersteps_edit_UI_startsession(client, live_server, measure_memory_usage, datastore_path):

    assert os.getenv('PLAYWRIGHT_DRIVER_URL'), "Needs PLAYWRIGHT_DRIVER_URL set for this test"

    # Add a watch first
    test_url = url_for('test_interactive_html_endpoint', _external=True)
    test_url = test_url.replace('localhost.localdomain', 'cdio')
    test_url = test_url.replace('localhost', 'cdio')

    uuid = client.application.config.get('DATASTORE').add_watch(url=test_url, extras={'fetch_backend': 'html_webdriver', 'paused': True})

    # Test starting a browsersteps session (POST only - it spins up a real browser)
    res = client.post(
        url_for("browser_steps.browsersteps_start_session", uuid=uuid),
        follow_redirects=True
    )

    assert res.status_code == 200
    assert res.is_json
    json_data = res.get_json()
    assert 'browsersteps_session_id' in json_data
    assert json_data['browsersteps_session_id']  # Not empty

    browsersteps_session_id = json_data['browsersteps_session_id']

    # Verify the session exists in browsersteps_sessions
    from changedetectionio.blueprint.browser_steps import browsersteps_sessions, browsersteps_watch_to_session
    assert browsersteps_session_id in browsersteps_sessions
    assert uuid in browsersteps_watch_to_session
    assert browsersteps_watch_to_session[uuid] == browsersteps_session_id

    # Verify browsersteps UI shows up on edit page
    res = client.get(url_for("ui.ui_edit.edit_page", uuid=uuid))
    assert b'browsersteps-click-start' in res.data, "Browsersteps manual UI shows up"

    # Session should still exist after GET (not cleaned up yet)
    assert browsersteps_session_id in browsersteps_sessions
    assert uuid in browsersteps_watch_to_session

    # Test cleanup happens on save (POST)
    res = client.post(
        url_for("ui.ui_edit.edit_page", uuid=uuid),
        data={
            "url": test_url,
            "tags": "",
            'fetch_backend': "html_webdriver",
            "time_between_check_use_default": "y",
        },
        follow_redirects=True
    )
    assert b"Updated watch" in res.data

    # NOW verify the session was cleaned up after save
    assert browsersteps_session_id not in browsersteps_sessions
    assert uuid not in browsersteps_watch_to_session

    # Cleanup
    client.post(
        url_for("ui.form_delete", uuid="all"),
        follow_redirects=True
    )

def test_visual_selector_xpath_carries_no_page_markup(client, live_server, measure_memory_usage, datastore_path):
    # The scraped element id ends up in the selector that the Visual Selector displays, so it must
    # not be able to carry markup from the watched page into it.
    import json
    import zlib

    assert os.getenv('PLAYWRIGHT_DRIVER_URL'), "Needs PLAYWRIGHT_DRIVER_URL set for this test"

    # The same id on two elements, findUpTag() only returns a selector when the id is unique on the
    # page, so this is what reaches the fallback xpath builder
    duplicate_id = 'dupe"><img src=x onerror=console.log(1)>'
    page_content = f"""<html><body>
    <div id='{duplicate_id}' style="width:400px;height:300px">first</div>
    <div id='{duplicate_id}' style="width:400px;height:300px">second</div>
    <p id="unique" style="width:400px;height:60px">unique id, stays on the id shortcut</p>
    </body></html>"""

    test_url = url_for('test_endpoint', content=page_content, _external=True)
    test_url = test_url.replace('localhost.localdomain', 'cdio')
    test_url = test_url.replace('localhost', 'cdio')

    res = client.post(
        url_for("ui.ui_views.form_quick_watch_add"),
        data={"url": test_url, "tags": '', 'edit_and_watch_submit_button': 'Edit > Watch'},
        follow_redirects=True
    )
    assert b"Watch added in Paused state, saving will unpause" in res.data

    uuid = next(iter(live_server.app.config['DATASTORE'].data['watching']))
    res = client.post(
        url_for("ui.ui_edit.edit_page", uuid=uuid, unpause_on_save=1),
        data={
            "url": test_url,
            "tags": "",
            'fetch_backend': "html_webdriver",
            "time_between_check_use_default": "y",
        },
        follow_redirects=True
    )
    assert b"unpaused" in res.data
    wait_for_all_checks(client)

    with open(os.path.join(datastore_path, uuid, 'elements.deflate'), 'rb') as f:
        xpath_data = json.loads(zlib.decompress(f.read()).decode('utf-8'))

    xpaths = [str(sel.get('xpath')) for sel in xpath_data['size_pos']]
    assert xpaths, "Elements were scraped"

    for xpath in xpaths:
        assert '<' not in xpath, f"No markup from the page in the selector: {xpath}"
        assert '>' not in xpath, f"No markup from the page in the selector: {xpath}"

    # The two divs are still scraped, just addressed by their position instead
    assert any(x.startswith('/html/body/div') for x in xpaths), f"Duplicate-id elements still have a selector: {xpaths}"
    # A well behaved id is untouched
    assert '#unique' in xpaths, f"Unique id still uses the id selector: {xpaths}"

    client.post(
        url_for("ui.form_delete", uuid="all"),
        follow_redirects=True
    )


def _browser_can_reach(test_url):
    """CI's Chrome container reaches this process as cdio. A driver on this host does not."""
    driver = os.getenv('PLAYWRIGHT_DRIVER_URL', '')
    if '127.0.0.1' in driver or 'localhost' in driver:
        return test_url
    return test_url.replace('localhost.localdomain', 'cdio').replace('localhost', 'cdio')


def _click_xy_page(height, smooth):
    # Buttons record their own click. #decoy is never the target: it is where a click that
    # treats document coordinates as viewport coordinates can land.
    scroll = 'smooth' if smooth else 'auto'
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
html {{ scroll-behavior: {scroll}; }}
html, body {{ margin: 0; padding: 0; }}
body {{ height: {height}px; }}
button {{ width: 160px; height: 36px; }}
#below {{ position: absolute; left: 24px; top: 6000px; }}
#first {{ position: absolute; left: 24px; top: 180px; }}
#decoy {{ position: absolute; left: 420px; top: 2000px; }}
#lower {{ position: fixed; left: 24px; bottom: 90px; }}
#banner {{ position: fixed; left: 240px; bottom: 0; height: 40px; width: 180px; }}
</style></head><body>
<button id="below" onclick="hit('below')">below the fold</button>
<button id="first" onclick="hit('first')">first screen</button>
<button id="decoy" onclick="hit('decoy')">decoy</button>
<button id="lower" onclick="hit('lower')">lower half</button>
<button id="banner" onclick="hit('banner')">cookie banner</button>
<script>function hit(name) {{
  var mark = document.createElement('p');
  mark.id = 'clicked-' + name;
  mark.textContent = 'CLICKED-' + name.toUpperCase();
  document.body.appendChild(mark);
}}</script></body></html>"""


def _element_center(xpath_data, element_id):
    wanted = {f'#{element_id}', f'//*[@id="{element_id}"]'}
    for el in xpath_data.get('size_pos') or []:
        if el.get('xpath') in wanted:
            return el['left'] + el['width'] // 2, el['top'] + el['height'] // 2, el['top']
    have = [el.get('xpath') for el in xpath_data.get('size_pos') or []]
    raise AssertionError(f"element map has no #{element_id}: {have}")


def _run_click_xy(client, live_server, datastore_path, height, smooth, targets):
    """Fetch the page, click the element-map center of each target, return the preview."""
    import json
    import zlib

    assert os.getenv('PLAYWRIGHT_DRIVER_URL'), "Needs PLAYWRIGHT_DRIVER_URL set for this test"
    previous_delay = os.environ.get('WEBDRIVER_DELAY_BEFORE_CONTENT_READY')
    # The click itself is synchronous. The default extra wait is 5s and this test fetches twice.
    os.environ['WEBDRIVER_DELAY_BEFORE_CONTENT_READY'] = '0'
    try:
        client.post(url_for("ui.form_delete", uuid="all"), follow_redirects=True)
        test_url = _browser_can_reach(url_for('test_endpoint', content=_click_xy_page(height, smooth), _external=True))

        res = client.post(
            url_for("ui.ui_views.form_quick_watch_add"),
            data={"url": test_url, "tags": '', 'edit_and_watch_submit_button': 'Edit > Watch'},
            follow_redirects=True
        )
        assert b"Watch added in Paused state, saving will unpause" in res.data
        uuid = next(iter(live_server.app.config['DATASTORE'].data['watching']))

        # A watch with browser steps is always fetched by playwright, also under
        # FAST_PUPPETEER_CHROME_FETCHER. A no-op step here makes the element map come from the
        # same browser, with the same viewport, as the one that replays the clicks.
        # A step also runs capture_full_page_async before the action. On a page taller than the
        # chunk size that leaves the page scrolled, so the element map (scraped after the step)
        # is the one a Click X,Y is aimed with. Under the chunk size the capture enlarges the
        # viewport and scroll stays at 0.
        prime = {
            'browser_steps-0-operation': 'Execute JS',
            'browser_steps-0-selector': '',
            'browser_steps-0-optional_value': '1',
        }
        res = client.post(
            url_for("ui.ui_edit.edit_page", uuid=uuid, unpause_on_save=1),
            data={
                "url": test_url,
                "tags": "",
                'fetch_backend': "html_webdriver",
                "time_between_check_use_default": "y",
                **prime,
            },
            follow_redirects=True
        )
        assert b"unpaused" in res.data
        wait_for_all_checks(client)
        assert live_server.app.config['DATASTORE'].data['watching'][uuid].history_n >= 1, "First fetch did not complete"

        with open(os.path.join(datastore_path, uuid, 'elements.deflate'), 'rb') as f:
            xpath_data = json.loads(zlib.decompress(f.read()).decode('utf-8'))

        steps = {
            "url": test_url,
            "tags": "",
            'fetch_backend': "html_webdriver",
            "time_between_check_use_default": "y",
        }
        centers = {}
        for i, element_id in enumerate(targets):
            x, y, top = _element_center(xpath_data, element_id)
            centers[element_id] = (x, y, top)
            steps[f'browser_steps-{i}-operation'] = 'Click X,Y'
            steps[f'browser_steps-{i}-selector'] = ''
            steps[f'browser_steps-{i}-optional_value'] = f'{x},{y}'

        res = client.post(
            url_for("ui.ui_edit.edit_page", uuid=uuid),
            data=steps,
            follow_redirects=True
        )
        assert b"Updated watch" in res.data
        wait_for_all_checks(client)

        res = client.get(url_for("ui.ui_preview.preview_page", uuid=uuid), follow_redirects=True)
        return centers, res.data
    finally:
        if previous_delay is None:
            os.environ.pop('WEBDRIVER_DELAY_BEFORE_CONTENT_READY', None)
        else:
            os.environ['WEBDRIVER_DELAY_BEFORE_CONTENT_READY'] = previous_delay
        client.post(url_for("ui.form_delete", uuid="all"), follow_redirects=True)


def test_click_xy_hits_visible_points_and_below_fold(client, live_server, measure_memory_usage, datastore_path):
    # Shorter than the 10000px capture chunk, so the screenshot before the click does not
    # scroll. The fixed banner and the lower-half button are already in the viewport and
    # must be clicked without moving the page. The button at 6000px is not.
    centers, body = _run_click_xy(
        client, live_server, datastore_path,
        height=8000, smooth=True, targets=('banner', 'lower', 'below'),
    )
    assert centers['banner'][2] < 1400, f"banner should be in the first viewport, top={centers['banner'][2]}"
    assert centers['below'][1] > 6000, f"below-fold point should be under 6000px, got {centers['below']}"
    assert b'CLICKED-BANNER' in body
    assert b'CLICKED-LOWER' in body
    assert b'CLICKED-BELOW' in body
    assert b'CLICKED-DECOY' not in body


def test_click_xy_hits_after_tall_page_capture(client, live_server, measure_memory_usage, datastore_path):
    # Taller than the capture chunk, so the screenshot taken before the click leaves the
    # page scrolled. The fixed banner's element-map point is in that scrolled viewport and
    # must be clicked without scrolling again. The first-screen button is then above it.
    centers, body = _run_click_xy(
        client, live_server, datastore_path,
        height=16000, smooth=False, targets=('banner', 'first'),
    )
    assert centers['banner'][2] > 1500, f"capture should have left the page scrolled, banner top={centers['banner'][2]}"
    assert b'CLICKED-BANNER' in body
    assert b'CLICKED-FIRST' in body
    assert b'CLICKED-DECOY' not in body


def test_price_element_features(client, live_server, measure_memory_usage, datastore_path):
    """The element data has what is needed to find a product's price by how it looks.

    price-elements.html has one element per case. A price that the page splits over several elements
    ("$" + "39" + "." + "99", each in its own <span>) has to come out as ONE element that reads
    "$39.99" in the size of its biggest piece, with the pieces marked so they are not taken for the price.
    """
    import json
    import zlib
    from ..util import write_test_file_and_sync

    assert os.getenv('PLAYWRIGHT_DRIVER_URL'), "Needs PLAYWRIGHT_DRIVER_URL set for this test"

    with open(os.path.join(os.path.dirname(__file__), 'price-elements.html'), encoding='utf-8') as f:
        write_test_file_and_sync(os.path.join(datastore_path, "endpoint-content.txt"), f.read())

    test_url = url_for('test_endpoint', _external=True)
    test_url = test_url.replace('localhost.localdomain', 'cdio')
    test_url = test_url.replace('localhost', 'cdio')

    datastore = live_server.app.config['DATASTORE']
    uuid = datastore.add_watch(url=test_url, extras={'fetch_backend': 'html_webdriver'})
    wait_for_all_checks(client)

    watch = datastore.data['watching'][uuid]
    assert not watch.get('last_error'), watch.get('last_error')

    with open(os.path.join(datastore_path, uuid, 'elements.deflate'), 'rb') as f:
        elements = json.loads(zlib.decompress(f.read()).decode('utf-8'))['size_pos']

    by_xpath = {e['xpath']: e for e in elements}
    by_text = {}
    for e in elements:
        if e.get('text'):
            by_text.setdefault(e['text'], []).append(e)

    def element(selector):
        assert selector in by_xpath, f"{selector} should be in the element data, got {sorted(by_xpath)}"
        return by_xpath[selector]

    # The whole price in one element: just its text features
    plain = element('#plain-price')
    assert plain['text'] == '$1,649.00'
    assert plain['textLength'] == 9
    assert plain['hasDigit'] is True
    assert plain['hasDigitCurrency'] is True
    assert plain['pcNumerical'] == 67, "6 digits in 9 characters"
    assert plain['fontSize'] == '28px'
    assert plain['textHeight'] == 28
    assert 60 < plain['textWidth'] < 250, "The width of the text, in px"
    assert 't_r' not in plain and 't_g' not in plain and 't_b' not in plain, "The text colour is not sent: it did not help to find the price"
    assert not plain.get('isPriceGroup') and not plain.get('inPriceGroup')

    # Every price that is split over elements is one group, and nothing else is
    price_groups = [e for e in elements if e.get('isPriceGroup')]
    assert sorted(e['text'] for e in price_groups) == ['$1,769.95', '$24.50', '$39.99', '$39.99', '$79.00', '1.299,00€', '1199.00DKK', '22.59', '2399.00元', '41,99', '€24,90', '₹1,29,999', '￡54.90'], \
        f"Unexpected price groups {[(e['xpath'], e['text']) for e in price_groups]}"
    assert not any(e.get('inPriceGroup') for e in price_groups), "A group is never also a piece of another"
    by_id = lambda name: next(e for e in elements if name in e['xpath'] and e.get('hasDigit'))
    assert by_id('price-with-a-note')['text'] == '$202.40', "Words after the price in a tag that is not scanned are not part of it"
    assert by_id('price-with-a-note')['fontSize'] == '28px', "And it has the size of the price, not of the note"
    assert by_id('price-and-old-price')['text'] == '$483.65' and not by_id('price-and-old-price').get('strike'), \
        "The price to pay and the struck one next to it are not one text: the one to pay"
    assert by_id('two-live-prices').get('text') != '$11.00', "Two prices and neither is struck: no telling which, left as it is"
    no_currency = next(e for e in price_groups if e['text'] == '22.59')
    assert 'small-cents-no-currency' in no_currency['xpath'] and not no_currency['hasDigitCurrency'], \
        "A number and much smaller cents is a price, also with no currency: it does not say that there is one"
    assert not [e for e in elements if 'two-numbers-one-size' in e['xpath'] and e.get('isPriceGroup')], "Two numbers of one size are not joined"

    # The price is the <span> that shows "$39.99", not the "39" in it, and not with the copy for
    # screen readers that would make it "$39.99$39.99"
    split = [e for e in price_groups if e['text'] == '$39.99' and e['xpath'] != '#unscanned-tags']
    assert len(split) == 1, f"One element for the split price, got {[e['xpath'] for e in split]}"
    split = split[0]
    assert split['fontSize'] == '28px', "A split price has the size of its biggest piece, the '39'"
    assert split['hasDigitCurrency'] is True
    assert split['textLength'] == 6
    assert split['textWidth'] > 30
    for piece in ('39', '99'):
        assert len(by_text.get(piece, [])) == 1, f"The '{piece}' of the split price is still listed"
        assert by_text[piece][0].get('inPriceGroup'), f"'{piece}' is marked as a piece of a price"
        assert not by_text[piece][0].get('isPriceGroup')

    # A copy for screen readers that is clipped away (the other common way) is not part of the price
    assert element('#clipped-copy')['text'] == '$24.50'
    assert element('#clipped-copy').get('isPriceGroup')

    # Cents in their own small element with no separator are cents, not "$176995"
    cents = element('#cents-no-separator')
    assert cents['text'] == '$1,769.95'
    assert cents.get('isPriceGroup')
    assert cents['fontSize'] == '28px'

    # <b> and <sup> are not listed themselves, their text belongs to the element around them
    assert element('#unscanned-tags')['text'] == '$39.99'
    assert element('#unscanned-tags')['hasDigitCurrency'] is True

    # The currency in its own <span> inside a <bdi>, and a currency after the amount
    assert element('#currency-in-bdi')['text'] == '€24,90'
    assert element('#currency-in-bdi').get('isPriceGroup')
    assert element('#currency-after')['text'] == '1.299,00€'
    assert element('#currency-after').get('isPriceGroup')

    assert element('#currency-code')['hasDigitCurrency'] is True, "A currency code counts as a currency, 'CZK63.69'"

    # A line through a price: the price it was. Only said when it is so
    assert element('#struck-old').get('strike') is True, "A price in <s> has a line through it"
    assert 'strike' not in element('#struck-now'), "The price next to it has not"
    assert element('#struck-split').get('strike') is True and element('#struck-split')['text'] == '$79.00', "Also for a split price, from a style higher up"
    assert 'strike' not in element('#plain-price')
    assert element('#struck-tag-no-line').get('strike') is True, "<del> says it also when a stylesheet took the line away"
    assert element('#struck-drawn').get('strike') is True, "A bar drawn over the price by ::after"
    assert 'strike' not in element('#struck-drawn-now')
    assert 'strike' not in element('#underlined-box'), "A border under a box is not a line through the price"

    # A word next to the price is left out of it, and the cents can come before the currency
    labelled = element('#label-before')
    assert labelled.get('isPriceGroup') and labelled['text'] == '1199.00DKK', f"'Price 1199 00 DKK' is the price 1199.00DKK, got {labelled}"
    assert labelled['hasDigitCurrency'] is True
    assert not element('#label-whole-price').get('isPriceGroup'), "A label and a price that is already one element is not a group"

    # Not prices, or more than one price: left as they are
    for selector in ('#rating', '#two-prices', '#was-now'):
        assert not element(selector).get('isPriceGroup'), f"{selector} is not one price"
    for text in ('4', 'out of 5 stars', '$10.00', '$12.00', '$49.99'):
        assert by_text.get(text), f"'{text}' should be listed"
        assert not any(e.get('inPriceGroup') or e.get('isPriceGroup') for e in by_text[text]), \
            f"'{text}' is not a piece of a split price"
    assert len(by_text['$10.00']) == 1 and len(by_text['$12.00']) == 1, "Two prices next to each other stay two elements"

    # Text without a digit: only that it has none and how long it is. No text, colour or measuring, that is most
    # of the elements of a page
    no_digit = element('#no-digit')
    assert no_digit['hasDigit'] is False
    assert no_digit['textLength'] == len('Add to cart')
    for key in ('text', 'textWidth', 'textHeight', 'pcNumerical'):
        assert key not in no_digit, f"{key} should only be there for text with a digit"

    # Far down the page: listed for the Visual Selector as before, but none of the text work is done
    below = element('#below-fold')
    assert below['top'] >= 3000
    assert 'textLength' not in below and 'text' not in below

    # Whatever has a digit has all the text features, with the types the price element model reads
    for e in elements:
        if not e.get('hasDigit'):
            continue
        for key in ('textLength', 'pcNumerical', 'textWidth', 'textHeight'):
            assert isinstance(e[key], int), f"{key} of {e['xpath']} should be a whole number, got {e[key]!r}"
        assert isinstance(e['hasDigit'], bool) and isinstance(e['hasDigitCurrency'], bool)
        assert 0 <= e['pcNumerical'] <= 100

    client.post(url_for("ui.form_delete", uuid="all"), follow_redirects=True)
