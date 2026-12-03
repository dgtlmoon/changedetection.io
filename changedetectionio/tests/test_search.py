from flask import url_for
from .util import set_original_response, set_modified_response, live_server_setup
import re
import time



def test_basic_search(client, live_server, measure_memory_usage, datastore_path):
    

    urls = ['https://localhost:12300?first-result=1',
            'https://localhost:5000?second-result=1'
            ]
    res = client.post(
        url_for("imports.import_page"),
        data={"urls": "\r\n".join(urls)},
        follow_redirects=True
    )

    assert b"2 Imported" in res.data

    # By URL
    res = client.get(url_for("watchlist.index") + "?q=first-res")
    assert urls[0].encode('utf-8') in res.data
    assert urls[1].encode('utf-8') not in res.data

    # By Title

    res = client.post(
        url_for("ui.ui_edit.edit_page", uuid="first"),
        data={"title": "xxx-title", "url": urls[0], "tags": "", "headers": "", 'fetch_backend': "html_requests", "time_between_check_use_default": "y"},
        follow_redirects=True
    )
    assert b"Updated watch." in res.data

    res = client.get(url_for("watchlist.index") + "?q=xxx-title")
    assert urls[0].encode('utf-8') in res.data
    assert urls[1].encode('utf-8') not in res.data


def test_search_in_tag_limit(client, live_server, measure_memory_usage, datastore_path):
    

    urls = ['https://localhost:12300?first-result=1 tag-one',
            'https://localhost:5000?second-result=1 tag-two'
            ]
    res = client.post(
        url_for("imports.import_page"),
        data={"urls": "\r\n".join(urls)},
        follow_redirects=True
    )

    assert b"2 Imported" in res.data

    # By URL

    res = client.get(url_for("watchlist.index") + "?q=first-res")
    # Split because of the import tag separation
    assert urls[0].split(' ')[0].encode('utf-8') in res.data, urls[0].encode('utf-8')
    assert urls[1].split(' ')[0].encode('utf-8') not in res.data, urls[0].encode('utf-8')

    # By Title
    res = client.post(
        url_for("ui.ui_edit.edit_page", uuid="first"),
        data={"title": "xxx-title", "url": urls[0].split(' ')[0], "tags": urls[0].split(' ')[1], "headers": "",
              'fetch_backend': "html_requests", "time_between_check_use_default": "y"},
        follow_redirects=True
    )
    assert b"Updated watch." in res.data

    res = client.get(url_for("watchlist.index") + "?q=xxx-title")
    assert urls[0].split(' ')[0].encode('utf-8') in res.data, urls[0].encode('utf-8')
    assert urls[1].split(' ')[0].encode('utf-8') not in res.data, urls[0].encode('utf-8')



def test_search_modal_form_action(client, live_server, measure_memory_usage, datastore_path):
    # The search modal submits as a plain GET form, so its action has to carry the
    # reverse-proxy sub-path (SCRIPT_NAME), otherwise search jumps to the host root.
    res = client.get(url_for("watchlist.index"))
    assert b'<form id="search-form" method="GET" action="/">' in res.data

    res = client.get("/", base_url="http://localhost/sub-path")
    assert b'<form id="search-form" method="GET" action="/sub-path/">' in res.data


def test_search_modal_tag_field_is_filterable(client, live_server, measure_memory_usage, datastore_path):
    # The modal carries the active tag as a hidden field so a search stays scoped to the
    # tag you were viewing. The field name has to be the one the watchlist filters on.
    urls = ['https://localhost:12300?first-result=1 tag-one',
            'https://localhost:5000?second-result=1 tag-two'
            ]
    res = client.post(
        url_for("imports.import_page"),
        data={"urls": "\r\n".join(urls)},
        follow_redirects=True
    )
    assert b"2 Imported" in res.data

    res = client.get(url_for("watchlist.index") + "?tag=tag-one")
    form = re.search(rb'<form id="search-form".*?</form>', res.data, re.DOTALL)
    assert form, "search modal form not rendered"
    field = re.search(rb'<input name="([^"]+)" type="hidden" value="([^"]+)"', form.group(0))
    assert field, f"no populated hidden tag field in {form.group(0)}"
    name, value = field.group(1).decode(), field.group(2).decode()

    # The scoping is spelled out in the modal, so narrowed results aren't a surprise
    assert b'Searching in current group' in form.group(0)
    assert b'tag-one' in form.group(0)

    # 'localhost' matches both watches, so only the tag field can narrow it down
    res = client.get(url_for("watchlist.index") + f"?q=localhost&{name}={value}")
    assert urls[0].split(' ')[0].encode('utf-8') in res.data
    assert urls[1].split(' ')[0].encode('utf-8') not in res.data, f"'{name}' is not filtered on by the watchlist"


def test_search_by_any_part_of_the_uuid(client, live_server, measure_memory_usage, datastore_path):
    """A watch is found by its UUID or a part of it from anywhere in it, from five characters."""
    datastore = client.application.config.get('DATASTORE')
    first = datastore.add_watch(url=url_for('test_endpoint', _external=True) + '?uuid-search=first')
    second = datastore.add_watch(url=url_for('test_endpoint', _external=True) + '?uuid-search=second')

    def found(q):
        page = client.get(url_for("watchlist.index", q=q)).data
        return (b'uuid-search=first' in page, b'uuid-search=second' in page)

    # A part that only the first one has, so the result cannot be the second one's by chance
    part = next(first[i:i + 6] for i in range(3, len(first) - 6) if first[i:i + 6] not in second)
    assert found(first) == (True, False), "The whole UUID"
    assert found(part) == (True, False), "From the middle of it"
    assert found(part.upper()) == (True, False), "In either case"
    assert found(first[-8:]) == (True, False), "Its end"
    # Too short to be meant as a UUID: it is only looked for in the title, address and error
    assert found(first[:4]) == (False, False)

    datastore.delete(first)
    datastore.delete(second)


def test_search_modal_says_what_it_searches_and_has_a_place_for_recent_searches(client, live_server, measure_memory_usage, datastore_path):
    res = client.get(url_for("watchlist.index"))
    form = re.search(rb'<form id="search-form".*?</form>', res.data, re.DOTALL).group(0)
    assert b'URL, UUID, title or error text' in form
    # Empty and hidden as it arrives: search-modal.js fills it from this browser's cookie
    assert b'<div id="search-modal-recent" hidden>' in form
    assert b'Recent searches' in form
