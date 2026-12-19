#!/usr/bin/env python3
import io
import os
import time

from flask import url_for

from .util import live_server_setup, wait_for_all_checks, delete_all_watches


# def test_setup(client, live_server, measure_memory_usage, datastore_path):
   #  live_server_setup(live_server) # Setup on conftest per function

def test_import(client, live_server, measure_memory_usage, datastore_path):
    # Give the endpoint time to spin up
    wait_for_all_checks(client)

    res = client.post(
        url_for("imports.import_page"),
        data={
            "distill-io": "",
            "urls": """https://example.com
https://example.com tag1
https://example.com tag1, other tag"""
        },
        follow_redirects=True,
    )
    assert b"3 Imported" in res.data
    assert b"tag1" in res.data
    assert b"other tag" in res.data
    delete_all_watches(client)

    # Clear flask alerts
    res = client.get( url_for("watchlist.index"))
    res = client.get( url_for("watchlist.index"))

def test_import_url_with_jinja2_whitespace(client, live_server, measure_memory_usage, datastore_path):
    """Spaces inside a jinja2 block are part of the URL, not the URL/tag separator #1516"""
    wait_for_all_checks(client)

    test_url = url_for('test_return_query', _external=True)
    full_url = test_url + "?date={% now 'utc', '%d' %}"

    res = client.post(
        url_for("imports.import_page"),
        data={
            "distill-io": "",
            "urls": full_url + " tag-a"
        },
        follow_redirects=True,
    )

    assert b"1 Imported" in res.data
    assert b"tag-a" in res.data

    # The jinja2 block should survive intact, only the space after it separates the tags
    urls = [watch.get('url') for watch in live_server.app.config['DATASTORE'].data['watching'].values()]
    assert urls == [full_url]

    delete_all_watches(client)

    # Clear flask alerts
    res = client.get( url_for("watchlist.index"))
    res = client.get( url_for("watchlist.index"))

def test_skipped_url_import_keeps_tags(client, live_server, measure_memory_usage, datastore_path):
    from bs4 import BeautifulSoup

    row = 'htps://example.com release notes, follow up'
    res = client.post(url_for('imports.import_page'), data={'urls': row})

    assert res.status_code == 200
    assert b'1 Skipped' in res.data
    textarea = BeautifulSoup(res.data, 'html.parser').find('textarea', attrs={'name': 'urls'})
    assert textarea.get_text().strip() == row


def xtest_import_skip_url(client, live_server, measure_memory_usage, datastore_path):


    # Give the endpoint time to spin up
    time.sleep(1)

    res = client.post(
        url_for("imports.import_page"),
        data={
            "distill-io": "",
            "urls": """https://example.com
:ht000000broken
"""
        },
        follow_redirects=True,
    )
    assert b"1 Imported" in res.data
    assert b"ht000000broken" in res.data
    assert b"1 Skipped" in res.data
    delete_all_watches(client)
    # Clear flask alerts
    res = client.get( url_for("watchlist.index"))

def test_import_distillio(client, live_server, measure_memory_usage, datastore_path):

    distill_data='''
{
    "client": {
        "local": 1
    },
    "data": [
        {
            "name": "Unraid | News",
            "uri": "https://unraid.net/blog",
            "config": "{\\"selections\\":[{\\"frames\\":[{\\"index\\":0,\\"excludes\\":[],\\"includes\\":[{\\"type\\":\\"xpath\\",\\"expr\\":\\"(//div[@id='App']/div[contains(@class,'flex')]/main[contains(@class,'relative')]/section[contains(@class,'relative')]/div[@class='container']/div[contains(@class,'flex')]/div[contains(@class,'w-full')])[1]\\"}]}],\\"dynamic\\":true,\\"delay\\":2}],\\"ignoreEmptyText\\":true,\\"includeStyle\\":false,\\"dataAttr\\":\\"text\\"}",
            "tags": ["nice stuff", "nerd-news"],
            "content_type": 2,
            "state": 40,
            "schedule": "{\\"type\\":\\"INTERVAL\\",\\"params\\":{\\"interval\\":4447}}",
            "ts": "2022-03-27T15:51:15.667Z"
        }
    ]
}		   

'''

    # Give the endpoint time to spin up
    time.sleep(1)
    delete_all_watches(client)
    res = client.post(
        url_for("imports.import_page"),
        data={
            "distill-io": distill_data,
            "urls" : ''
        },
        follow_redirects=True,
    )


    assert b"Unable to read JSON file, was it broken?" not in res.data
    assert b"1 Imported from Distill.io" in res.data

    res = client.get( url_for("ui.ui_edit.edit_page", uuid="first"))

    assert b"https://unraid.net/blog" in res.data
    assert b"Unraid | News" in res.data


    # flask/wtforms should recode this, check we see it
    # wtforms encodes it like id=&#39 ,but html.escape makes it like id=&#x27
    # - so just check it manually :(
    #import json
    #import html
    #d = json.loads(distill_data)
    # embedded_d=json.loads(d['data'][0]['config'])
    # x=html.escape(embedded_d['selections'][0]['frames'][0]['includes'][0]['expr']).encode('utf-8')
    assert b"xpath:(//div[@id=&#39;App&#39;]/div[contains(@class,&#39;flex&#39;)]/main[contains(@class,&#39;relative&#39;)]/section[contains(@class,&#39;relative&#39;)]/div[@class=&#39;container&#39;]/div[contains(@class,&#39;flex&#39;)]/div[contains(@class,&#39;w-full&#39;)])[1]" in res.data

    # did the tags work?
    res = client.get( url_for("watchlist.index"))

    # check tags
    assert b"nice stuff" in res.data
    assert b"nerd-news" in res.data

    delete_all_watches(client)
    # Clear flask alerts
    res = client.get(url_for("watchlist.index"))

def test_import_distillio_css_exclude(client, live_server, measure_memory_usage, datastore_path):
    '''A Distill.io CSS exclude must be stored as a list of selectors, a bare string is split into one selector per character when the watch is checked'''
    import json

    delete_all_watches(client)

    config = {'selections': [{'frames': [{'index': 0,
                                          'excludes': [{'type': 'css', 'expr': '.ad-banner'}],
                                          'includes': [{'type': 'css', 'expr': '#main'}]}]}]}
    distill_data = json.dumps({'data': [{'name': 'Exclude test',
                                         'uri': 'https://example.com/distill-exclude-test',
                                         'config': json.dumps(config),
                                         'tags': []}]})

    res = client.post(
        url_for('imports.import_page'),
        data={'distill-io': distill_data, 'urls': ''},
        follow_redirects=True,
    )
    assert b'1 Imported from Distill.io' in res.data

    watches = [w for w in live_server.app.config['DATASTORE'].data['watching'].values()
               if w.get('url') == 'https://example.com/distill-exclude-test']
    assert len(watches) == 1
    assert watches[0].get('include_filters') == ['#main']
    assert watches[0].get('subtractive_selectors') == ['.ad-banner']

    delete_all_watches(client)

def test_import_custom_xlsx(client, live_server, measure_memory_usage, datastore_path):
    """Test can upload a excel spreadsheet and the watches are created correctly"""

    

    dirname = os.path.dirname(__file__)
    filename = os.path.join(dirname, 'import/spreadsheet.xlsx')
    with open(filename, 'rb') as f:

        data= {
            'file_mapping': 'custom',
            'custom_xlsx[col_0]': '1',
            'custom_xlsx[col_1]': '3',
            'custom_xlsx[col_2]': '5',
            'custom_xlsx[col_3]': '4',
            'custom_xlsx[col_type_0]': 'title',
            'custom_xlsx[col_type_1]': 'url',
            'custom_xlsx[col_type_2]': 'include_filters',
            'custom_xlsx[col_type_3]': 'interval_minutes',
            'xlsx_file': (io.BytesIO(f.read()), 'spreadsheet.xlsx')
        }

    res = client.post(
        url_for("imports.import_page"),
        data=data,
        follow_redirects=True,
    )

    assert b'4 imported from custom .xlsx' in res.data
    # Because this row was actually just a header with no usable URL, we should get an error
    assert b'Error processing row number 1' in res.data

    res = client.get(
        url_for("watchlist.index")
    )

    assert b'Somesite results ABC' in res.data
    assert b'City news results' in res.data

    # Just find one to check over
    for uuid, watch in live_server.app.config['DATASTORE'].data['watching'].items():
        if watch.get('title') == 'Somesite results ABC':
            filters = watch.get('include_filters')
            assert filters[0] == '/html[1]/body[1]/div[4]/div[1]/div[1]/div[1]||//*[@id=\'content\']/div[3]/div[1]/div[1]||//*[@id=\'content\']/div[1]'
            assert watch.get('time_between_check') == {'weeks': 0, 'days': 1, 'hours': 6, 'minutes': 24, 'seconds': 0}

    delete_all_watches(client)

def test_import_watchete_xlsx(client, live_server, measure_memory_usage, datastore_path):
    """Test can upload a excel spreadsheet and the watches are created correctly"""

    
    dirname = os.path.dirname(__file__)
    filename = os.path.join(dirname, 'import/spreadsheet.xlsx')
    with open(filename, 'rb') as f:

        data= {
            'file_mapping': 'wachete',
            'xlsx_file': (io.BytesIO(f.read()), 'spreadsheet.xlsx')
        }

    res = client.post(
        url_for("imports.import_page"),
        data=data,
        follow_redirects=True,
    )

    assert b'4 imported from Wachete .xlsx' in res.data

    res = client.get(
        url_for("watchlist.index")
    )

    assert b'Somesite results ABC' in res.data
    assert b'City news results' in res.data

    # Just find one to check over
    for uuid, watch in live_server.app.config['DATASTORE'].data['watching'].items():
        if watch.get('title') == 'Somesite results ABC':
            filters = watch.get('include_filters')
            assert filters[0] == '/html[1]/body[1]/div[4]/div[1]/div[1]/div[1]||//*[@id=\'content\']/div[3]/div[1]/div[1]||//*[@id=\'content\']/div[1]'
            assert watch.get('time_between_check') == {'weeks': 0, 'days': 1, 'hours': 6, 'minutes': 24, 'seconds': 0}
            assert watch.get('fetch_backend') == 'html_requests' # Has inactive 'dynamic wachet'

        if watch.get('title') == 'JS website':
            assert watch.get('fetch_backend') == 'html_webdriver' # Has active 'dynamic wachet'

        if watch.get('title') == 'system default website':
            assert watch.get('fetch_backend') == 'system' # uses default if blank

    delete_all_watches(client)


def test_import_wachete_xlsx_row_counter(client, live_server, measure_memory_usage, datastore_path):
    """Row counter in Wachete XLSX import must advance even after a failed row.

    Regression: row_id was only incremented in the try/else (on success), so
    after any failure the counter froze and all subsequent errors cited the
    stale number.  With the enumerate() fix, row 5 must say "row 5", not "row 3".
    """
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    # Header row (row 1)
    ws.append(['Name', 'Id', 'Url', 'Interval (min)', 'XPath', 'Dynamic Wachet', 'Portal Wachet', 'Folder'])
    # Row 2: valid
    ws.append(['Site A', '001', 'https://example.com/a', 60, None, None, None, None])
    # Row 3: bad URL — must report row 3
    ws.append(['Site B', '002', 'not-a-valid-url', 60, None, None, None, None])
    # Row 4: valid
    ws.append(['Site C', '003', 'https://example.com/c', 60, None, None, None, None])
    # Row 5: bad URL — must report row 5, not "row 3" (the pre-fix stale value)
    ws.append(['Site D', '004', 'also-not-valid', 60, None, None, None, None])

    xlsx_bytes = io.BytesIO()
    wb.save(xlsx_bytes)
    xlsx_bytes.seek(0)

    res = client.post(
        url_for("imports.import_page"),
        data={'file_mapping': 'wachete', 'xlsx_file': (xlsx_bytes, 'test.xlsx')},
        follow_redirects=True,
    )

    assert b'2 imported from Wachete .xlsx' in res.data
    assert b'Error processing row number 3' in res.data
    assert b'Error processing row number 5' in res.data

    delete_all_watches(client)


def test_import_wachete_xlsx_column_without_title(client, live_server, measure_memory_usage, datastore_path):
    """A value in a column that has no title in the first row is left out, the rest of the row is imported."""
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    # The third column has no title
    ws.append(['Name', 'Url', None, 'Dynamic Wachet'])
    for n, stray in enumerate(['some note', 0, False, '']):
        ws.append([f'Untitled column {n}', url_for('test_endpoint', _external=True, id=n), stray, True])

    xlsx_bytes = io.BytesIO()
    wb.save(xlsx_bytes)
    xlsx_bytes.seek(0)

    res = client.post(
        url_for("imports.import_page"),
        data={'file_mapping': 'wachete', 'xlsx_file': (xlsx_bytes, 'test.xlsx')},
        follow_redirects=True,
    )

    assert b'4 imported from Wachete .xlsx' in res.data
    assert b'Error processing row number' not in res.data

    watches = live_server.app.config['DATASTORE'].data['watching'].values()
    assert sorted(w.get('title') for w in watches) == [f'Untitled column {n}' for n in range(4)]
    # The columns after the untitled one are still read
    assert all(w.get('fetch_backend') == 'html_webdriver' for w in watches)

    delete_all_watches(client)


def test_import_custom_xlsx_row_counter(client, live_server, measure_memory_usage, datastore_path):
    """Row counter in custom XLSX import must reflect the actual row, not always row 1.

    Regression: row_i was incremented in the else clause of the *outer* try/except
    (which only fired once, after the whole loop), so every URL-validation error
    inside the loop reported "row 1".  With enumerate() the third row must say
    "row 3", not "row 1".
    """
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    # Row 1: bad URL — must report row 1
    ws.append(['not-valid-url-row1'])
    # Row 2: valid
    ws.append(['https://example.com/b'])
    # Row 3: bad URL — must report row 3, not "row 1" (the pre-fix value)
    ws.append(['not-valid-url-row3'])
    # Row 4: valid
    ws.append(['https://example.com/d'])

    xlsx_bytes = io.BytesIO()
    wb.save(xlsx_bytes)
    xlsx_bytes.seek(0)

    res = client.post(
        url_for("imports.import_page"),
        data={
            'file_mapping': 'custom',
            'custom_xlsx[col_0]': '1',
            'custom_xlsx[col_type_0]': 'url',
            'xlsx_file': (xlsx_bytes, 'test.xlsx'),
        },
        follow_redirects=True,
    )

    assert b'2 imported from custom .xlsx' in res.data
    assert b'Error processing row number 1' in res.data
    assert b'Error processing row number 3' in res.data

    delete_all_watches(client)
