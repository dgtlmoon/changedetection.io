import io
import os
import re
import shutil
import time
import pytest

from flask import url_for
from zipfile import ZipFile, ZIP_DEFLATED

from changedetectionio.tests.util import set_modified_response
from .util import live_server_setup, wait_for_all_checks, delete_all_watches
from .. import strtobool
from ..guard import guard_enabled


def set_original_response(datastore_path):
    test_return_data = """<html>
    <head><title>head title</title></head>
    <body>
     Some initial text<br>
     <p>Which is across multiple lines</p>
     <br>
     So let's see what happens.  <br>
     <span class="foobar-detection" style='display:none'></span>
     </body>
     </html>
    """

    with open(os.path.join(datastore_path, "endpoint-content.txt"), "w") as f:
        f.write(test_return_data)
    return None


def test_favicon(client, live_server, measure_memory_usage, datastore_path):
    # Attempt to fetch it, make sure that works
    SVG_BASE64 = 'PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAxIDEiLz4='
    uuid = client.application.config.get('DATASTORE').add_watch(url='https://localhost')
    live_server.app.config['DATASTORE'].data['watching'][uuid].bump_favicon(url="favicon-set-type.svg",
                                                                            favicon_base_64=SVG_BASE64
                                                                            )


    res = client.get(url_for('static_content', group='favicon', filename=uuid))
    assert res.status_code == 200
    assert len(res.data) > 10

    res = client.get(url_for('static_content', group='..', filename='__init__.py'))
    assert res.status_code != 200


    res = client.get(url_for('static_content', group='.', filename='../__init__.py'))
    assert res.status_code != 200

    # Traverse by filename protection
    res = client.get(url_for('static_content', group='js', filename='../styles/styles.css'))
    assert res.status_code != 200

def test_svg_favicon_is_served_sandboxed(client, live_server, measure_memory_usage, datastore_path):
    """A favicon is the watched site's file, served from our origin. An SVG one can hold script that would run
    when its address is opened as a page: both the UI's and the API's answer say sandbox, and nosniff."""
    import base64
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><script>fetch("/settings")</script></svg>'
    datastore = client.application.config.get('DATASTORE')
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True))
    datastore.data['watching'][uuid].bump_favicon(url="favicon.svg", favicon_base_64=base64.b64encode(svg).decode(),
                                                  mime_type='image/svg+xml')
    api_key = datastore.data['settings']['application'].get('api_access_token')

    for res in (client.get(url_for('static_content', group='favicon', filename=uuid)),
                client.get(url_for('watchfavicon', uuid=uuid), headers={'x-api-key': api_key})):
        assert res.status_code == 200
        assert res.data == svg
        assert res.headers['Content-Type'].startswith('image/svg+xml')
        csp = res.headers['Content-Security-Policy']
        assert 'sandbox' in csp and "default-src 'none'" in csp
        assert res.headers['X-Content-Type-Options'] == 'nosniff'

    delete_all_watches(client)


def test_svg_favicon_with_xml_declaration_is_served_as_svg(client, live_server, measure_memory_usage, datastore_path):
    """An SVG opening with <?xml was served as application/xml when it was longer than the part of the file that
    was looked at, and a browser doesn't draw that in an <img>. Other XML is still not called an image."""
    import base64
    datastore = client.application.config.get('DATASTORE')
    padding = b'<!-- ' + b'x' * 5000 + b' -->'
    declaration = b'<?xml version="1.0" encoding="UTF-8"?>\n'

    for body, expected in (
            (declaration + b'<svg xmlns="http://www.w3.org/2000/svg">' + padding + b'</svg>\n', 'image/svg+xml'),
            (declaration + b'<rss>' + padding + b'</rss>\n', 'application/xml'),
    ):
        uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True))
        datastore.data['watching'][uuid].bump_favicon(url="favicon.svg", favicon_base_64=base64.b64encode(body).decode(),
                                                      mime_type='image/svg+xml')
        res = client.get(url_for('static_content', group='favicon', filename=uuid))
        assert res.status_code == 200
        assert res.headers['Content-Type'].startswith(expected)

        # The type is in the ETag: a copy held under another type is replaced, the same one is a 304
        etag = res.headers['ETag']
        assert expected in etag
        url = url_for('static_content', group='favicon', filename=uuid)
        assert client.get(url, headers={'If-None-Match': etag}).status_code == 304
        assert client.get(url, headers={'If-None-Match': etag.replace(expected, 'image/other')}).status_code == 200

    delete_all_watches(client)


def test_favicon_inline_data_uri(client, live_server, measure_memory_usage, datastore_path):
    """
    bump_favicon() must handle a data URI as the url parameter.
    Previously this logged "Cant work out file extension from 'data:image/png;base64,...'" and bailed.
    The mime_type from the data URI should be used to pick the correct extension.
    """
    import base64
    import os

    # 1x1 transparent PNG (minimal valid PNG bytes)
    PNG_BYTES = (
        b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
        b'\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01'
        b'\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82'
    )
    png_b64 = base64.b64encode(PNG_BYTES).decode()
    data_uri = f"data:image/png;base64,{png_b64}"

    uuid = client.application.config.get('DATASTORE').add_watch(url='https://localhost')
    watch = live_server.app.config['DATASTORE'].data['watching'][uuid]

    # Should NOT raise / bail — must save as favicon.png
    watch.bump_favicon(url=data_uri, favicon_base_64=png_b64, mime_type='image/png')

    favicon_fname = watch.get_favicon_filename()
    assert favicon_fname is not None, "Favicon should have been saved"
    assert favicon_fname.endswith('.png'), f"Expected .png extension, got: {favicon_fname}"

    full_path = os.path.join(watch.data_dir, favicon_fname)
    assert os.path.getsize(full_path) == len(PNG_BYTES)

    # Also verify it's served correctly via the static route
    res = client.get(url_for('static_content', group='favicon', filename=uuid))
    assert res.status_code == 200
    assert res.data == PNG_BYTES


def test_favicon_mime_type_overrides_url_extension(client, live_server, measure_memory_usage, datastore_path):
    """
    mime_type parameter takes precedence over the URL path extension.
    A URL ending in .ico but with mime_type='image/png' should save as .png.
    """
    import base64
    import os

    PNG_BYTES = (
        b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
        b'\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01'
        b'\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82'
    )
    png_b64 = base64.b64encode(PNG_BYTES).decode()

    uuid = client.application.config.get('DATASTORE').add_watch(url='https://localhost')
    watch = live_server.app.config['DATASTORE'].data['watching'][uuid]

    watch.bump_favicon(url='https://example.com/favicon.ico', favicon_base_64=png_b64, mime_type='image/png')

    favicon_fname = watch.get_favicon_filename()
    assert favicon_fname is not None
    assert favicon_fname.endswith('.png'), f"mime_type should override URL extension, got: {favicon_fname}"


def test_favicon_oversized_rejected(client, live_server, measure_memory_usage, datastore_path):
    """Favicons larger than 1 MB must be silently dropped."""
    import base64
    import os

    oversized = b'\x00' * (1 * 1024 * 1024 + 1)
    oversized_b64 = base64.b64encode(oversized).decode()

    uuid = client.application.config.get('DATASTORE').add_watch(url='https://localhost')
    watch = live_server.app.config['DATASTORE'].data['watching'][uuid]

    result = watch.bump_favicon(url='https://example.com/big.png', favicon_base_64=oversized_b64, mime_type='image/png')

    assert result is None, "bump_favicon should return None for oversized favicon"
    assert watch.get_favicon_filename() is None, "No favicon file should have been written"


def test_bad_access(client, live_server, measure_memory_usage, datastore_path):

    res = client.post(
        url_for("imports.import_page"),
        data={"urls": 'https://localhost'},
        follow_redirects=True
    )

    assert b"1 Imported" in res.data
    wait_for_all_checks(client)

    # Attempt to add a body with a GET method
    res = client.post(
        url_for("ui.ui_edit.edit_page", uuid="first"),
        data={
              "url": 'javascript:alert(document.domain)',
              "tags": "",
              "method": "GET",
              "fetch_backend": "html_requests",
              "body": "",
              "time_between_check_use_default": "y"},
        follow_redirects=True
    )

    assert b'Watch protocol is not permitted or invalid URL format' in res.data

    res = client.post(
        url_for("ui.ui_views.form_quick_watch_add"),
        data={"url": '            javascript:alert(123)', "tags": ''},
        follow_redirects=True
    )

    assert b'Watch protocol is not permitted or invalid URL format' in res.data

    res = client.post(
        url_for("ui.ui_views.form_quick_watch_add"),
        data={"url": '%20%20%20javascript:alert(123)%20%20', "tags": ''},
        follow_redirects=True
    )

    assert b'Watch protocol is not permitted or invalid URL format' in res.data


    res = client.post(
        url_for("ui.ui_views.form_quick_watch_add"),
        data={"url": ' source:javascript:alert(document.domain)', "tags": ''},
        follow_redirects=True
    )

    assert b'Watch protocol is not permitted or invalid URL format' in res.data

    res = client.post(
        url_for("ui.ui_views.form_quick_watch_add"),
        data={"url": 'https://i-wanna-xss-you.com?hereis=<script>alert(1)</script>', "tags": ''},
        follow_redirects=True
    )

    assert b'Watch protocol is not permitted or invalid URL format' in res.data

def _runner_test_various_file_slash(client, file_uri):

    client.post(
        url_for("ui.ui_views.form_quick_watch_add"),
        data={"url": file_uri, "tags": ''},
        follow_redirects=True
    )
    wait_for_all_checks(client)
    res = client.get(url_for("watchlist.index"))

    substrings = [b"URLs with hostname components are not permitted", b"No connection adapters were found for"]


    # If it is enabled at test time
    if strtobool(os.getenv('ALLOW_FILE_URI', 'false')):
        if file_uri.startswith('file:///'):
            # This one should be the full qualified path to the file and should get the contents of this file
            res = client.get(
                url_for("ui.ui_preview.preview_page", uuid="first"),
                follow_redirects=True
            )
            assert b'_runner_test_various_file_slash' in res.data
        else:
            # This will give some error from requests or if it went to chrome, will give some other error :-)
            assert any(s in res.data for s in substrings)

    delete_all_watches(client)

def test_file_slash_access(client, live_server, measure_memory_usage, datastore_path):
    

    # file: is NOT permitted by default, so it will be caught by ALLOW_FILE_URI check

    test_file_path = os.path.abspath(__file__)
    _runner_test_various_file_slash(client, file_uri=f"file://{test_file_path}")
#    _runner_test_various_file_slash(client, file_uri=f"file:/{test_file_path}")
#    _runner_test_various_file_slash(client, file_uri=f"file:{test_file_path}") # CVE-2024-56509

def test_xss(client, live_server, measure_memory_usage, datastore_path):
    
    from changedetectionio.notification import (
        default_notification_format
    )
    # the template helpers were named .jinja which meant they were not having jinja2 autoescape enabled.
    res = client.post(
        url_for("settings.notifications.apprise"),
        data={"notification_urls": '"><img src=x onerror=alert(document.domain)>',
              "notification_title": '"><img src=x onerror=alert(document.domain)>',
              "notification_body": '"><img src=x onerror=alert(document.domain)>',
              "notification_format": default_notification_format},
        follow_redirects=True
    )

    assert b"<img src=x onerror=alert(" not in res.data
    assert b"&lt;img" in res.data

    # Check that even forcing an update directly still doesnt get to the frontend
    set_original_response(datastore_path=datastore_path)
    XSS_HACK = 'javascript:alert(document.domain)'
    uuid = client.application.config.get('DATASTORE').add_watch(url=url_for('test_endpoint', _external=True))
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)
    set_modified_response(datastore_path=datastore_path)
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)

    live_server.app.config['DATASTORE'].data['watching'][uuid]['url']=XSS_HACK


    res = client.get(url_for("ui.ui_preview.preview_page", uuid=uuid))
    assert XSS_HACK.encode('utf-8') not in res.data and res.status_code == 200
    client.get(url_for("ui.ui_diff.diff_history_page", uuid=uuid))
    assert XSS_HACK.encode('utf-8') not in res.data and res.status_code == 200
    res = client.get(url_for("watchlist.index"))
    assert XSS_HACK.encode('utf-8') not in res.data and res.status_code == 200


def test_xss_watch_last_error(client, live_server, measure_memory_usage, datastore_path):
    set_original_response(datastore_path=datastore_path)
    # Add our URL to the import page
    res = client.post(
        url_for("imports.import_page"),
        data={"urls": url_for('test_endpoint', _external=True)},
        follow_redirects=True
    )

    assert b"1 Imported" in res.data

    wait_for_all_checks(client)
    res = client.post(
        url_for("ui.ui_edit.edit_page", uuid="first"),
        data={
            "include_filters": '<a href="https://foobar"></a><script>alert(123);</script>',
            "url": url_for('test_endpoint', _external=True),
            'fetch_backend': "html_requests",
            "time_between_check_use_default": "y"
        },
        follow_redirects=True
    )
    assert b"Updated watch." in res.data
    wait_for_all_checks(client)
    res = client.get(url_for("watchlist.index"))

    assert b"<script>alert(123);</script>" not in res.data  # this text should be there
    assert b'&lt;a href=&#34;https://foobar&#34;&gt;&lt;/a&gt;&lt;script&gt;alert(123);&lt;/script&gt;' in res.data
    assert b"https://foobar" in res.data # this text should be there


def test_ghsa_xjq7_46h5_gcv2_invalid_url_flash_is_escaped(client, live_server, measure_memory_usage, datastore_path):
    """The "URL is invalid" message must show the watch's URL as text, never as markup."""
    datastore = client.application.config.get('DATASTORE')

    # The markup sits in a string literal that renders to nothing, so the check of the rendered URL never sees
    # it, and the division raises on about half of the renders: the URL can be added and still fail later.
    payload = "<img src=x onerror=alert(document.domain) alt=flash-test>"
    url = url_for('test_endpoint', _external=True) + "?{{'" + payload + "'[:0]}}{{1//([0,1]|random)}}"

    uuid = None
    for _ in range(200):
        # Paused, nothing is fetched
        uuid = datastore.add_watch(url=url, extras={'paused': True})
        if uuid:
            break
    assert uuid, "The URL should get through validation on one of the tries"

    # The message is flashed while the list is rendered, so it shows on a later load
    flashed = None
    for _ in range(200):
        res = client.get(url_for("watchlist.index"))
        assert res.status_code == 200
        assert payload.encode() not in res.data
        m = re.search(rb'<li class="error">(.+?is invalid and cannot be used.+?)</li>', res.data, re.DOTALL)
        if m:
            flashed = m.group(1)
            break
    assert flashed, "The invalid URL message should have been shown"

    # The link to the edit page still works, the URL inside it is text
    assert f'<a href="{url_for("ui.ui_edit.edit_page", uuid=uuid)}#general">'.encode() in flashed
    assert b'&lt;img src=x onerror=alert(document.domain) alt=flash-test&gt;' in flashed
    assert b'<img' not in flashed

    delete_all_watches(client)


def test_ghsa_qw99_q5rc_hmvf_edit_dialogs_show_url_as_text(client, live_server, measure_memory_usage, datastore_path):
    """The Delete and Clear History questions on the edit page must show the watch's URL as text, never as markup."""
    import html
    datastore = client.application.config.get('DATASTORE')

    # The markup sits in a string literal that renders to a number, so the check of the rendered URL never sees it
    url = url_for('test_endpoint', _external=True) + "?q={{'<img src=x onerror=alert(document.domain)>'|length}}"
    # Paused, nothing is fetched
    uuid = datastore.add_watch(url=url, extras={'paused': True})
    assert uuid, "The URL should get through validation"
    # "Clear History" is only there when there is some
    datastore.data['watching'][uuid].save_history_blob(contents="some text", timestamp=str(int(time.time())), snapshot_id='test')

    page = client.get(url_for("ui.ui_edit.edit_page", uuid=uuid)).get_data(as_text=True)

    for title in ('Delete Watch?', 'Clear History?'):
        m = re.search(r'data-confirm-title="%s"\s+data-confirm-message="([^"]*)"' % re.escape(title), page)
        assert m, f"'{title}' should be on the page"
        # What the browser reads out of the attribute, which modal.js then uses as HTML
        question = html.unescape(m.group(1))
        assert question.startswith('<p>Are you sure you want to'), "The question's own markup still works"
        assert '<img' not in question
        shown = re.search(r'<strong>(.*?)</strong>', question).group(1)
        assert '<' not in shown and html.unescape(shown) == url, "It is shown as the text it is"

    delete_all_watches(client)


def test_login_redirect_safe_urls(client, live_server, measure_memory_usage, datastore_path):
    """
    Test that safe redirect URLs work correctly in login flow.
    This verifies the fix for open redirect vulnerabilities while maintaining
    legitimate redirect functionality for both authenticated and unauthenticated users.
    """

    # Test 1: Accessing /login?redirect=/settings when not logged in
    # Should show the login form with redirect parameter preserved
    res = client.get(
        url_for("login", redirect="/settings"),
        follow_redirects=False
    )
    # Should show login form
    assert res.status_code == 200
    # Check that the redirect is preserved in the hidden form field
    assert b'name="redirect"' in res.data

    # Test 2: Valid internal redirect with query parameters
    res = client.get(
        url_for("login", redirect="/settings?tab=notifications"),
        follow_redirects=False
    )
    assert res.status_code == 200
    # Check that the redirect is preserved
    assert b'value="/settings?tab=notifications"' in res.data

    # Test 3: Malicious external URL should be blocked and default to watchlist
    res = client.get(
        url_for("login", redirect="https://evil.com/phishing"),
        follow_redirects=False
    )
    # Should show login form
    assert res.status_code == 200
    # The redirect parameter in the form should NOT contain the evil URL
    # Check the actual input value, not just anywhere in the page
    assert b'value="https://evil.com' not in res.data
    assert b'value="/evil.com' not in res.data
    assert b'name="redirect"' in res.data

    # With flaskapi-guard enabled it refuses these attack URLs itself with a 400
    login_ok_codes = (200, 400) if guard_enabled() else (200,)

    # Test 4: Double-slash attack should be blocked
    res = client.get(
        url_for("login", redirect="//evil.com"),
        follow_redirects=False
    )
    assert res.status_code in login_ok_codes
    # Should not have the malicious URL in the redirect input value
    assert b'value="//evil.com"' not in res.data

    # Test 5: Protocol handler exploit should be blocked
    res = client.get(
        url_for("login", redirect="javascript:alert(document.domain)"),
        follow_redirects=False
    )
    assert res.status_code in login_ok_codes
    # Should not have javascript: in the redirect input value
    assert b'value="javascript:' not in res.data

    # Test 6: At-symbol obfuscation attack should be blocked
    res = client.get(
        url_for("login", redirect="//@evil.com"),
        follow_redirects=False
    )
    assert res.status_code == 200
    # Should not have the malicious URL in the redirect input value
    assert b'value="//@evil.com"' not in res.data

    # Test 7: Multiple slashes attack should be blocked
    res = client.get(
        url_for("login", redirect="////evil.com"),
        follow_redirects=False
    )
    assert res.status_code in login_ok_codes
    # Should not have the malicious URL in the redirect input value
    assert b'value="////evil.com"' not in res.data


def test_login_redirect_with_password(client, live_server, measure_memory_usage, datastore_path):
    """
    Test that redirect functionality works correctly when a password is set.
    This ensures that notifications can always link to /login and users will
    be redirected to the correct page after authentication.
    """

    # Set a password
    from changedetectionio import store
    import base64
    import hashlib

    # Generate a test password
    password = "test123"
    salt = os.urandom(32)
    key = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, 100000)
    salted_pass = base64.b64encode(salt + key).decode('ascii')

    # Set the password in the datastore
    client.application.config['DATASTORE'].data['settings']['application']['password'] = salted_pass

    # Test 1: Try to access /login?redirect=/settings without being logged in
    # Should show login form and preserve redirect parameter
    res = client.get(
        url_for("login", redirect="/settings"),
        follow_redirects=False
    )
    assert res.status_code == 200
    assert b"Password" in res.data
    # Check that redirect parameter is preserved in the form
    assert b'name="redirect"' in res.data
    assert b'value="/settings"' in res.data

    # Test 2: Submit correct password with redirect parameter
    # Should redirect to /settings after successful login
    res = client.post(
        url_for("login"),
        data={"password": password, "redirect": "/settings"},
        follow_redirects=True
    )
    assert res.status_code == 200
    # Should be on settings page
    assert b"Settings" in res.data or b"settings" in res.data

    # Test 3: Now that we're logged in, accessing /login?redirect=/settings
    # should redirect immediately without showing login form
    res = client.get(
        url_for("login", redirect="/"),
        follow_redirects=True
    )
    assert res.status_code == 200
    assert b"Already logged in" in res.data

    # Test 4: Malicious redirect should be blocked even with correct password
    res = client.post(
        url_for("login"),
        data={"password": password, "redirect": "https://evil.com"},
        follow_redirects=True
    )
    # Should redirect to watchlist index instead of evil.com
    assert b"evil.com" not in res.data

    # Logout for cleanup
    client.post(url_for("logout"))

    # Test 5: Incorrect password with redirect should stay on login page
    res = client.post(
        url_for("login"),
        data={"password": "wrongpassword", "redirect": "/settings"},
        follow_redirects=True
    )
    assert res.status_code == 200
    assert b"Incorrect password" in res.data or b"password" in res.data

    # Clear the password
    del client.application.config['DATASTORE'].data['settings']['application']['password']


def test_login_redirect_from_protected_page(client, live_server, measure_memory_usage, datastore_path):
    """
    Test the complete redirect flow: accessing a protected page while logged out
    should redirect to login with the page URL, then redirect back after login.
    This is the real-world scenario where users try to access /edit/uuid or /settings
    and need to login first.
    """
    import base64
    import hashlib

    # Add a watch first
    set_original_response(datastore_path=datastore_path)
    res = client.post(
        url_for("imports.import_page"),
        data={"urls": url_for('test_endpoint', _external=True)},
        follow_redirects=True
    )
    assert b"1 Imported" in res.data
    wait_for_all_checks(client)

    # Set a password
    password = "test123"
    salt = os.urandom(32)
    key = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, 100000)
    salted_pass = base64.b64encode(salt + key).decode('ascii')
    client.application.config['DATASTORE'].data['settings']['application']['password'] = salted_pass

    # Logout to ensure we're not authenticated
    client.post(url_for("logout"))

    # Try to access a protected page (edit page for first watch)
    res = client.get(
        url_for("ui.ui_edit.edit_page", uuid="first"),
        follow_redirects=False
    )

    # Should redirect to login with the edit page as redirect parameter
    assert res.status_code in [302, 303]
    assert '/login' in res.location
    assert 'redirect=' in res.location or 'redirect=%2F' in res.location

    # Follow the redirect to login page
    res = client.get(res.location, follow_redirects=False)
    assert res.status_code == 200
    assert b'Password' in res.data

    # The redirect parameter should be preserved in the login form
    # It should contain the edit page URL
    assert b'name="redirect"' in res.data
    assert b'value="/edit/first"' in res.data or b'value="%2Fedit%2Ffirst"' in res.data

    # Now login with correct password and the redirect parameter
    res = client.post(
        url_for("login"),
        data={"password": password, "redirect": "/edit/first"},
        follow_redirects=False
    )

    # Should redirect to the edit page
    assert res.status_code in [302, 303]
    assert '/edit/first' in res.location

    # Follow the redirect to verify we're on the edit page
    res = client.get(res.location, follow_redirects=True)
    assert res.status_code == 200
    # Should see edit page content
    assert b'Edit' in res.data or b'Watching' in res.data

    # Cleanup
    client.post(url_for("logout"))
    del client.application.config['DATASTORE'].data['settings']['application']['password']


def test_logout_with_redirect(client, live_server, measure_memory_usage, datastore_path):
    """
    Test that logout preserves the current page URL, so after re-login
    the user returns to where they were before logging out.
    Example: User is on /edit/uuid, clicks logout, then logs back in and
    returns to /edit/uuid.
    """
    import base64
    import hashlib

    # Set a password and login
    password = "test123"
    salt = os.urandom(32)
    key = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, 100000)
    salted_pass = base64.b64encode(salt + key).decode('ascii')
    client.application.config['DATASTORE'].data['settings']['application']['password'] = salted_pass

    # Login
    res = client.post(
        url_for("login"),
        data={"password": password},
        follow_redirects=True
    )
    assert res.status_code == 200

    # Now logout with a redirect parameter (simulating logout from /settings)
    res = client.post(
        url_for("logout", redirect="/settings"),
        follow_redirects=False
    )

    # Should redirect to login with the redirect parameter
    assert res.status_code in [302, 303]
    assert '/login' in res.location
    assert 'redirect=' in res.location or 'redirect=%2F' in res.location

    # Follow the redirect to login page
    res = client.get(res.location, follow_redirects=False)
    assert res.status_code == 200
    assert b'Password' in res.data
    # The redirect parameter should be preserved
    assert b'value="/settings"' in res.data or b'value="%2Fsettings"' in res.data

    # Login again with the redirect
    res = client.post(
        url_for("login"),
        data={"password": password, "redirect": "/settings"},
        follow_redirects=False
    )

    # Should redirect back to settings
    assert res.status_code in [302, 303]
    assert '/settings' in res.location or 'settings' in res.location

    # Cleanup
    del client.application.config['DATASTORE'].data['settings']['application']['password']


def test_static_directory_traversal(client, live_server, measure_memory_usage, datastore_path):
    """
    Test that the static file serving route properly blocks directory traversal attempts.
    This tests the fix for GHSA-9jj8-v89v-xjvw (CVE pending).

    The vulnerability was in /static/<group>/<filename> where the sanitization regex
    allowed dots, enabling "../" traversal to read application source files.

    The fix changed the regex from r'[^\w.-]+' to r'[^a-z0-9_]+' which blocks dots.
    """

    # With flaskapi-guard enabled it refuses the path traversal itself with a 400
    blocked_codes = [404, 403, 400] if guard_enabled() else [404, 403]

    # Test 1: Direct .. traversal attempt (URL-encoded)
    res = client.get(
        "/static/%2e%2e/flask_app.py",
        follow_redirects=False
    )
    # Should be blocked (404 or 403)
    assert res.status_code in blocked_codes, f"Expected one of {blocked_codes}, got {res.status_code}"
    # Should NOT contain application source code
    assert b"def static_content" not in res.data
    assert b"changedetection_app" not in res.data

    # Test 2: Direct .. traversal attempt (unencoded)
    res = client.get(
        "/static/../flask_app.py",
        follow_redirects=False
    )
    assert res.status_code in blocked_codes, f"Expected one of {blocked_codes}, got {res.status_code}"
    assert b"def static_content" not in res.data

    # Test 3: Multiple dots traversal
    res = client.get(
        "/static/..../flask_app.py",
        follow_redirects=False
    )
    assert res.status_code in [404, 403], f"Expected 404/403, got {res.status_code}"
    assert b"def static_content" not in res.data

    # Test 4: Try to access other application files
    for filename in ["__init__.py", "datastore.py", "store.py"]:
        res = client.get(
            f"/static/%2e%2e/{filename}",
            follow_redirects=False
        )
        assert res.status_code in [404, 403], f"File {filename} should be blocked"
        # Should not contain Python code indicators
        assert b"import" not in res.data or b"# Test" in res.data  # Allow "1 Imported" etc

    # Test 5: Verify legitimate static files still work
    # Note: We can't test actual files without knowing what exists,
    # but we can verify the sanitization doesn't break valid groups
    res = client.get(
        "/static/images/test.png",  # Will 404 if file doesn't exist, but won't traverse
        follow_redirects=False
    )
    # Should get 404 (file not found) not 403 (blocked)
    # This confirms the group name "images" is valid
    assert res.status_code == 404

    # Test 6: Ensure hyphens and dots are blocked in group names
    res = client.get(
        "/static/../../../etc/passwd",
        follow_redirects=False
    )
    assert res.status_code in [404, 403]
    assert b"root:" not in res.data

    # Test 7: Test that underscores still work (they're allowed)
    res = client.get(
        "/static/visual_selector_data/test.json",
        follow_redirects=False
    )
    # visual_selector_data is a real group, but requires auth
    # Should get 403 (not authenticated) or 404 (file not found), not a path traversal
    assert res.status_code in [403, 404]


def test_ssrf_private_ip_blocked(client, live_server, monkeypatch, measure_memory_usage, datastore_path):
    """
    SSRF protection: IANA-reserved/private IP addresses are blocked at fetch-time, not add-time.

    Watches targeting private/reserved IPs can be *added* freely; the block happens when the
    fetcher actually tries to reach the URL (via validate_iana_url() in call_browser()).

    Covers:
    1. is_private_hostname() correctly classifies all reserved ranges
    2. is_safe_valid_url() ALLOWS private-IP URLs at add-time (IANA check moved to fetch-time)
    3. ALLOW_IANA_RESTRICTED_ADDRESSES has no effect on add-time; it only controls fetch-time
    4. UI form accepts private-IP URLs at add-time without error
    5. Requests fetcher blocks fetch-time DNS rebinding (fresh check on every fetch)
    6. Requests fetcher blocks redirects that lead to a private IP (open-redirect bypass)

    conftest.py sets ALLOW_IANA_RESTRICTED_ADDRESSES=true globally so the test
    server (localhost) keeps working for all other tests.  monkeypatch temporarily
    overrides it to 'false' here, and is automatically restored after the test.
    """
    from unittest.mock import patch, MagicMock
    from changedetectionio.validate_url import is_safe_valid_url, is_private_hostname

    monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false')

    # ------------------------------------------------------------------
    # 1. is_private_hostname() — unit tests across all reserved ranges
    # ------------------------------------------------------------------
    private_hosts = [
        '127.0.0.1',          # loopback
        '10.0.0.1',           # RFC 1918
        '172.16.0.1',         # RFC 1918
        '192.168.1.1',        # RFC 1918
        '169.254.169.254',    # link-local / AWS metadata endpoint
        '::1',                # IPv6 loopback
        'fc00::1',            # IPv6 unique local
        'fe80::1',            # IPv6 link-local
    ]
    for host in private_hosts:
        assert is_private_hostname(host), f"{host} should be identified as private/reserved"

    for host in ['8.8.8.8', '1.1.1.1']:
        assert not is_private_hostname(host), f"{host} should be identified as public"

    # ------------------------------------------------------------------
    # 2. is_safe_valid_url() ALLOWS private-IP URLs at add-time
    #    IANA check is no longer done here — it moved to fetch-time validate_iana_url()
    # ------------------------------------------------------------------
    private_ip_urls = [
        'http://127.0.0.1/',
        'http://10.0.0.1/',
        'http://172.16.0.1/',
        'http://192.168.1.1/',
        'http://169.254.169.254/',
        'http://169.254.169.254/latest/meta-data/iam/security-credentials/',
        'http://[::1]/',
        'http://[fc00::1]/',
        'http://[fe80::1]/',
    ]
    for url in private_ip_urls:
        assert is_safe_valid_url(url), f"{url} should be allowed by is_safe_valid_url (IANA check is at fetch-time)"

    # ------------------------------------------------------------------
    # 3. ALLOW_IANA_RESTRICTED_ADDRESSES does not affect add-time validation
    #    It only controls fetch-time blocking inside validate_iana_url()
    # ------------------------------------------------------------------
    monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'true')
    assert is_safe_valid_url('http://127.0.0.1/'), \
        "Private IP should be allowed at add-time regardless of ALLOW_IANA_RESTRICTED_ADDRESSES"

    monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false')
    assert is_safe_valid_url('http://127.0.0.1/'), \
        "Private IP should be allowed at add-time regardless of ALLOW_IANA_RESTRICTED_ADDRESSES"

    # ------------------------------------------------------------------
    # 4. UI form accepts private-IP URLs at add-time
    #    The watch is created; the SSRF block fires later at fetch-time
    # ------------------------------------------------------------------
    for url in ['http://127.0.0.1/', 'http://169.254.169.254/latest/meta-data/']:
        res = client.post(
            url_for('ui.ui_views.form_quick_watch_add'),
            data={'url': url, 'tags': ''},
            follow_redirects=True
        )
        assert b'Watch protocol is not permitted or invalid URL format' not in res.data, \
            f"UI should accept {url} at add-time (SSRF is blocked at fetch-time)"

    # ------------------------------------------------------------------
    # 5. Fetch-time DNS-rebinding check in the requests fetcher
    #    Simulates: URL passed add-time validation with a public IP, but
    #    by fetch time DNS has been rebound to a private IP.
    # ------------------------------------------------------------------
    from changedetectionio.content_fetchers.requests import fetcher as RequestsFetcher

    f = RequestsFetcher()

    # Patch the underlying is_private_hostname in validate_url — the fetcher now goes through
    # is_url_private_or_parser_confused() (GHSA-rph4-96w6-q594), which calls it transitively.
    with patch('changedetectionio.validate_url.is_private_hostname', return_value=True):
        with pytest.raises(Exception, match='private/reserved'):
            f._run_sync(
                url='http://example.com/',
                timeout=5,
                request_headers={},
                request_body=None,
                request_method='GET',
            )

    # ------------------------------------------------------------------
    # 6. Redirect-to-private-IP blocked (open-redirect SSRF bypass)
    #    Public host returns a 302 pointing at an IANA-reserved address.
    # ------------------------------------------------------------------
    mock_redirect = MagicMock()
    mock_redirect.is_redirect = True
    mock_redirect.status_code = 302
    mock_redirect.headers = {'Location': 'http://169.254.169.254/latest/meta-data/'}

    def _private_only_for_redirect(hostname):
        # Initial host is "public"; the redirect target is private
        return hostname in {'169.254.169.254', '10.0.0.1', '172.16.0.1',
                            '192.168.0.1', '127.0.0.1', '::1'}

    with patch('changedetectionio.validate_url.is_private_hostname',
               side_effect=_private_only_for_redirect):
        with patch('requests.Session.request', return_value=mock_redirect):
            with pytest.raises(Exception, match='Redirect blocked'):
                f._run_sync(
                    url='http://example.com/',
                    timeout=5,
                    request_headers={},
                    request_body=None,
                    request_method='GET',
                )


def test_unresolvable_hostname_is_allowed(client, live_server, monkeypatch):
    """
    Unresolvable hostnames must NOT be blocked at add-time when ALLOW_IANA_RESTRICTED_ADDRESSES=false.

    DNS failure (gaierror) at add-time does not mean the URL resolves to a private IP —
    the domain may simply be offline or not yet live. Blocking it would be a false positive.
    The real DNS-rebinding protection happens at fetch-time in call_browser().
    """
    from changedetectionio.validate_url import is_safe_valid_url

    monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false')

    url = 'http://this-host-does-not-exist-xyz987.invalid/some/path'

    # Should pass URL validation despite being unresolvable
    assert is_safe_valid_url(url), \
        "Unresolvable hostname should pass is_safe_valid_url — DNS failure is not a private-IP signal"

    # Should be accepted via the UI form and appear in the watch list
    res = client.post(
        url_for('ui.ui_views.form_quick_watch_add'),
        data={'url': url, 'tags': ''},
        follow_redirects=True
    )
    assert b'Watch protocol is not permitted or invalid URL format' not in res.data, \
        "UI should not reject a URL just because its hostname is unresolvable"

    res = client.get(url_for('watchlist.index'))
    assert b'this-host-does-not-exist-xyz987.invalid' in res.data, \
        "Unresolvable hostname watch should appear in the watch overview list"


@pytest.mark.parametrize("url", [
    "https://example.com/{{watch_url}}",
    "https://example.com/{% if foo %}bar{% endif %}",
    "https://example.com/api?q={%22key%22:1}",
])
def test_is_safe_valid_url_accepts_valid_urls(url):
    from changedetectionio.validate_url import is_safe_valid_url
    assert is_safe_valid_url(url)


def test_ghsa_rph4_96w6_q594_urlparse_urllib3_parser_differential_ssrf(client, live_server, monkeypatch, measure_memory_usage, datastore_path):
    """
    GHSA-rph4-96w6-q594: SSRF via urlparse/urllib3 parser differential.

    A URL like  http://INTERNAL:8888\\@PUBLIC/  is parsed two different ways:
      - urlparse() treats \\@ as a credential separator     → hostname = PUBLIC
      - urllib3   treats \\  as a path character           → hostname = INTERNAL
    The pre-fetch SSRF check used urlparse(), but requests/urllib3 actually connected
    to INTERNAL. Fix: parser-agnostic gate that (a) blocks any URL containing a
    backslash and (b) validates every hostname both parsers produce.

    Covers:
      1. extract_url_hostnames() reveals BOTH hostnames for the payload
      2. is_url_private_or_parser_confused() blocks backslash payloads outright
      3. is_safe_valid_url() rejects backslash payloads at add-time
      4. The /api/v1/watch add endpoint rejects the payload
      5. The requests fetcher refuses the payload at fetch-time
       6. The redirect-following loop refuses a backslash payload in Location
    """
    from unittest.mock import patch, MagicMock
    from changedetectionio.validate_url import (
        extract_url_hostnames,
        is_safe_valid_url,
        is_url_private_or_parser_confused,
    )

    monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false')

    # The published proof-of-concept payload — backslash splits the two parsers' views.
    payload = "http://169.254.169.254:8888" + chr(92) + "@httpbin.org/latest/meta-data/"

    # ---------------------------------------------------------------
    # 1. extract_url_hostnames() returns BOTH parsers' hostnames
    # ---------------------------------------------------------------
    hosts = extract_url_hostnames(payload)
    assert '169.254.169.254' in hosts, \
        f"urllib3 sees 169.254.169.254 as the connect target; extract_url_hostnames must surface it. Got {hosts!r}"
    assert 'httpbin.org' in hosts, \
        f"urlparse sees httpbin.org; extract_url_hostnames must surface it too. Got {hosts!r}"

    # ---------------------------------------------------------------
    # 2. Parser-agnostic gate blocks the payload
    # ---------------------------------------------------------------
    assert is_url_private_or_parser_confused(payload), \
        "Parser-differential payload must be blocked by the SSRF gate"

    # And a plain backslash anywhere in the URL is enough to block, even without a private IP
    assert is_url_private_or_parser_confused("http://example.com" + chr(92) + "@evil.com/"), \
        "Any backslash in a URL must trigger the parser-differential block"

    # Sanity: a regular public URL is not blocked
    assert not is_url_private_or_parser_confused("http://example.com/path"), \
        "Plain public URLs must continue to pass the gate"

    # ---------------------------------------------------------------
    # 3. is_safe_valid_url() rejects backslash payloads at add-time
    # ---------------------------------------------------------------
    assert not is_safe_valid_url(payload), \
        "is_safe_valid_url must reject URLs containing a backslash (parser-differential vector)"

    # ---------------------------------------------------------------
    # 4. The watch-add API endpoint rejects the payload
    # ---------------------------------------------------------------
    api_key = live_server.app.config['DATASTORE'].data['settings']['application'].get('api_access_token')
    res = client.post(
        url_for('createwatch'),
        data='{"url": "%s", "fetch_backend": "html_requests"}' % payload,
        headers={'x-api-key': api_key, 'Content-Type': 'application/json'},
    )
    assert res.status_code >= 400, \
        f"API must refuse to create a watch for parser-differential URL; got status {res.status_code} body {res.data!r}"

    # ---------------------------------------------------------------
    # 5. Requests fetcher refuses the payload at fetch-time
    # ---------------------------------------------------------------
    from changedetectionio.content_fetchers.requests import fetcher as RequestsFetcher

    f = RequestsFetcher()
    with pytest.raises(Exception, match='private/reserved|parser-differential'):
        f._run_sync(
            url=payload,
            timeout=5,
            request_headers={},
            request_body=None,
            request_method='GET',
        )

    # ---------------------------------------------------------------
    # 6. A 302 Location header pointing at a backslash payload is blocked
    #    (open-redirect → SSRF via parser differential)
    # ---------------------------------------------------------------
    mock_redirect = MagicMock()
    mock_redirect.is_redirect = True
    mock_redirect.status_code = 302
    mock_redirect.headers = {'Location': payload}

    with patch('requests.Session.request', return_value=mock_redirect):
        with pytest.raises(Exception, match='Redirect blocked'):
            f._run_sync(
                url='http://example.com/',
                timeout=5,
                request_headers={},
                request_body=None,
                request_method='GET',
            )


def test_ghsa_7437_6jgc_3r98_backup_restore_history_key_path_traversal(client, live_server, measure_memory_usage, datastore_path):
    """
    GHSA-7437-6jgc-3r98: the left side of a history index line (the timestamp) is used to build
    "{timestamp}.html.br", a restored backup with a path there must not get a file outside the
    watch's directory served, and a key that is not a number must not break the pages that sort by it.
    """
    import brotli

    set_original_response(datastore_path=datastore_path)
    datastore = live_server.app.config['DATASTORE']
    api_key = datastore.data['settings']['application'].get('api_access_token')
    marker = b'OUTSIDE_WATCH_DIR_MARKER_7437'

    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True))
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)

    client.post(url_for("backups.request_backup"), follow_redirects=True)
    time.sleep(4)
    res = client.get(url_for("backups.download_backup", filename="latest"), follow_redirects=True)
    assert res.content_type == "application/zip"

    # The file the crafted index points at, next to the watch directories
    with open(os.path.join(datastore_path, 'outside-snapshot.html.br'), 'wb') as f:
        f.write(brotli.compress(b'<html><body>' + marker + b'</body></html>'))

    original_zip = ZipFile(io.BytesIO(res.data))
    tampered_buf = io.BytesIO()
    with ZipFile(tampered_buf, 'w', ZIP_DEFLATED) as new_zip:
        for item in original_zip.infolist():
            data = original_zip.read(item.filename)
            if item.filename.endswith('history.txt') and uuid in item.filename:
                # Keep the real snapshot filename so the lines pass the existing filename checks
                snapshot_fname = data.decode().strip().splitlines()[-1].split(',', 1)[1]
                data = f'SECRETKEY,{snapshot_fname}\n../outside-snapshot,{snapshot_fname}\n'.encode()
            new_zip.writestr(item, data)
        # A sub-directory that the "*.*" glob of Clear History picks up
        new_zip.writestr(f'{uuid}/history-../', '')

    res = client.post(
        url_for("backups.restore.backups_restore_start"),
        data={
            'zip_file': (io.BytesIO(tampered_buf.getvalue()), 'malicious_backup.zip'),
            'include_watches': 'y',
            'include_watches_replace_existing': 'y',
        },
        content_type='multipart/form-data',
        follow_redirects=True
    )
    assert res.status_code == 200
    time.sleep(2)

    watch = datastore.data['watching'][uuid]
    with open(os.path.join(watch.data_dir, 'history.txt')) as f:
        assert '../outside-snapshot,' in f.read(), "The crafted index should have been restored"
    assert os.path.isdir(os.path.join(watch.data_dir, 'history-..'))
    assert watch.history == {}, "Lines whose key is not a timestamp must be ignored"

    res = client.get(url_for("ui.ui_edit.watch_get_latest_html", uuid=uuid))
    assert marker not in res.data, "get-html served a file from outside the watch directory"

    res = client.post(url_for("ui.ui_edit.watch_get_preview_rendered", uuid=uuid), data={'include_filters': ''})
    assert marker not in res.data, "Filter preview served a file from outside the watch directory"

    res = client.get(url_for("watchsinglehistory", uuid=uuid, timestamp='latest') + '?html=1', headers={'x-api-key': api_key})
    assert marker not in res.data, "API snapshot HTML served a file from outside the watch directory"

    res = client.get(url_for("watchhistory", uuid=uuid), headers={'x-api-key': api_key})
    assert b'outside-snapshot' not in res.data and b'SECRETKEY' not in res.data

    # int() of the newest key was a 500 here
    res = client.get(url_for("watchlist.index"))
    assert res.status_code == 200

    # unlink() of the sub-directory was a 500 here
    res = client.post(url_for("ui.clear_watch_history", uuid=uuid), follow_redirects=True)
    assert res.status_code == 200
    assert not os.path.isfile(os.path.join(watch.data_dir, 'history.txt'))
    assert os.path.isfile(os.path.join(datastore_path, 'outside-snapshot.html.br'))


def test_ghsa_8757_69j2_hx56_backup_restore_history_path_traversal(client, live_server, measure_memory_usage, datastore_path):
    """
    GHSA-8757-69j2-hx56: Crafted backup ZIP with absolute path in history.txt must not
    expose arbitrary local files through the preview or API endpoints.

    Attack chain:
    1. Attacker creates a backup ZIP with a malicious history.txt containing an absolute
       path (e.g. /etc/passwd) as a snapshot reference.
    2. Victim restores the backup.
    3. Attacker reads the targeted file via the Preview page.

    The fix ensures history entries are always resolved to os.path.basename() joined with
    the watch's data_dir, and rejects entries that escape that directory.
    """
    set_original_response(datastore_path=datastore_path)

    datastore = live_server.app.config['DATASTORE']
    watch_url = url_for('test_endpoint', _external=True)

    # Create a real watch and trigger a check so we have a valid backup structure
    uuid = datastore.add_watch(url=watch_url)
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)

    # Download a legitimate backup to use as a template
    client.post(url_for("backups.request_backup"), follow_redirects=True)
    time.sleep(4)
    res = client.get(url_for("backups.download_backup", filename="latest"), follow_redirects=True)
    assert res.content_type == "application/zip"

    # Tamper: replace the history.txt inside the backup with a malicious entry
    # that points at /etc/passwd (a file that exists on any Unix system)
    original_zip = ZipFile(io.BytesIO(res.data))
    tampered_buf = io.BytesIO()
    with ZipFile(tampered_buf, 'w', ZIP_DEFLATED) as new_zip:
        for item in original_zip.infolist():
            data = original_zip.read(item.filename)
            # Replace the watch's history.txt with a malicious absolute path entry
            if item.filename.endswith('history.txt') and uuid in item.filename:
                data = b'1776969105,/etc/passwd\n'
            new_zip.writestr(item, data)

    tampered_buf.seek(0)
    tampered_zip_data = tampered_buf.read()

    # Restore the tampered backup
    res = client.post(
        url_for("backups.restore.backups_restore_start"),
        data={
            'zip_file': (io.BytesIO(tampered_zip_data), 'malicious_backup.zip'),
            'include_watches': 'y',
            'include_watches_replace_existing': 'y',
        },
        content_type='multipart/form-data',
        follow_redirects=True
    )
    assert res.status_code == 200
    time.sleep(2)

    # Now try to read the /etc/passwd contents via the Preview page using the injected timestamp
    res = client.get(
        url_for("ui.ui_preview.preview_page", uuid=uuid) + "?timestamp=1776969105",
        follow_redirects=True
    )

    # The preview must NOT contain typical /etc/passwd content
    assert b'root:' not in res.data, \
        "Preview must not expose /etc/passwd — history path traversal not blocked"
    assert b'/bin/' not in res.data or b'No history' in res.data or res.status_code in [404, 500], \
        "Preview must not serve arbitrary local files from a malicious history entry"


def test_ghsa_c72h_r65p_xp48_get_does_not_switch_processor_or_clear_history(client, live_server, measure_memory_usage, datastore_path):
    """GET /edit/<uuid>?switch_processor=<name> set the watch's processor and deleted its history - a GET, so
    without a CSRF token, and 'first' in place of the UUID meant the newest watch. A link was enough to wipe it."""
    set_original_response(datastore_path=datastore_path)
    datastore = client.application.config.get('DATASTORE')
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True))
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)
    set_modified_response(datastore_path=datastore_path)
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)

    watch = datastore.data['watching'][uuid]
    history_before = dict(watch.history)
    assert len(history_before) == 2

    for target in (uuid, 'first'):
        res = client.get(url_for("ui.ui_edit.edit_page", uuid=target, switch_processor='restock_diff'))
        assert res.status_code == 200
        assert watch.get('processor') == 'text_json_diff', "A GET must not change the processor"
        assert dict(watch.history) == history_before, "A GET must not delete the history"
        assert all(os.path.isfile(path) for path in history_before.values())

    delete_all_watches(client)


def _restore_zip_and_wait(client, datastore, zip_bytes, uuid):
    res = client.post(
        url_for("backups.restore.backups_restore_start"),
        data={
            'zip_file': (io.BytesIO(zip_bytes), 'backup.zip'),
            'include_watches': 'y',
            'include_watches_replace_existing': 'y',
        },
        content_type='multipart/form-data',
        follow_redirects=True
    )
    assert res.status_code == 200
    # The restore runs in a thread
    for _ in range(50):
        if uuid in datastore.data['watching']:
            break
        time.sleep(0.2)
    assert uuid in datastore.data['watching'], "The watch in the zip should have been restored"
    time.sleep(0.5)


def test_ghsa_hpjf_fmwg_9rwq_backup_restore_processor_name_path_traversal(client, live_server, measure_memory_usage, datastore_path):
    """
    GHSA-hpjf-fmwg-9rwq: the history index filename is built from the watch's processor name
    (history-{processor}.txt), and a restored watch.json kept whatever name it came with.

    'history-../..' only resolves when a directory called 'history-..' exists in the watch's
    directory, the restore copies the whole directory from the zip so the zip supplies it.
    """
    import json
    import uuid as uuid_builder

    datastore = live_server.app.config['DATASTORE']
    set_original_response(datastore_path=datastore_path)
    uuid = str(uuid_builder.uuid4())
    watch_url = url_for('test_endpoint', _external=True)

    # A directory beside the watch directories, with an index file the watch must never use
    outside_dir = os.path.join(datastore_path, 'hpjf-outside')
    os.makedirs(outside_dir)
    outside_index = os.path.join(outside_dir, 'idx.txt')
    outside_content = "1700000000,planted.txt\n1700000001,planted.txt\n"
    with open(outside_index, 'w') as f:
        f.write(outside_content)

    # {watch dir}/history-../../../hpjf-outside/idx.txt -> {datastore}/hpjf-outside/idx.txt
    bad_processor = '../../../hpjf-outside/idx'

    buf = io.BytesIO()
    with ZipFile(buf, 'w', ZIP_DEFLATED) as zf:
        zf.writestr(f"{uuid}/watch.json", json.dumps({'url': watch_url, 'processor': bad_processor, 'paused': True}))
        zf.writestr(f"{uuid}/history-../placeholder", "")
        zf.writestr(f"{uuid}/planted.txt", "planted")

    try:
        _restore_zip_and_wait(client, datastore, buf.getvalue(), uuid)
        watch = datastore.data['watching'][uuid]

        assert watch.get('processor') == 'text_json_diff', "A processor name with a path in it must not be kept"
        with open(os.path.join(datastore_path, uuid, 'watch.json')) as f:
            assert json.load(f).get('processor') == 'text_json_diff', "Nor saved to disk"

        assert watch.history_index_filename == 'history.txt'

        # Read: the outside file must not be taken as this watch's history index
        assert not watch.has_history
        assert '1700000000' not in watch.history
        res = client.get(url_for("watchlist.index"))
        assert res.status_code == 200
        api_key = datastore.data['settings']['application'].get('api_access_token')
        res = client.get(url_for("watchhistory", uuid=uuid), headers={'x-api-key': api_key})
        assert '1700000000' not in res.get_data(as_text=True)

        # Write: a check, a snapshot written straight to the watch and a trim must stay in the watch directory
        watch['paused'] = False
        client.get(url_for("ui.form_watch_checknow"), follow_redirects=True)
        wait_for_all_checks(client)
        watch.save_history_blob(contents="hello", timestamp=1700000100, snapshot_id="hpjf-a")
        watch.save_history_blob(contents="hello again", timestamp=1700000101, snapshot_id="hpjf-b")
        watch.history_trim(newest_n_items=1)
        assert os.path.isfile(os.path.join(datastore_path, uuid, 'history.txt'))

        with open(outside_index) as f:
            assert f.read() == outside_content, "The file outside the watch directory must be untouched"
        assert os.listdir(outside_dir) == ['idx.txt'], "Nothing may be created outside the watch directory"
    finally:
        shutil.rmtree(outside_dir, ignore_errors=True)
        delete_all_watches(client)


def test_ghsa_hpjf_fmwg_9rwq_processor_that_is_not_installed_is_kept(client, live_server, measure_memory_usage, datastore_path):
    """Only the shape of the name is checked: a watch of a plugin processor that is not installed
    right now keeps its processor (and so its history-{processor}.txt), through a restore too."""
    import json
    import uuid as uuid_builder

    datastore = live_server.app.config['DATASTORE']
    watch_url = url_for('test_endpoint', _external=True)

    watch = datastore.rehydrate_entity(str(uuid_builder.uuid4()), {'url': watch_url, 'processor': 'not_installed-processor2'})
    assert watch.get('processor') == 'not_installed-processor2'
    assert watch.history_index_filename == 'history-not_installed-processor2.txt'

    # Nothing given at all stays the default
    watch = datastore.rehydrate_entity(str(uuid_builder.uuid4()), {'url': watch_url})
    assert watch.get('processor') == 'text_json_diff'

    # The override is checked the same way
    watch = datastore.rehydrate_entity(str(uuid_builder.uuid4()), {'url': watch_url}, processor_override='restock_diff')
    assert watch.get('processor') == 'restock_diff'
    watch = datastore.rehydrate_entity(str(uuid_builder.uuid4()), {'url': watch_url, 'processor': 'restock_diff'},
                                       processor_override='../../x')
    assert watch.get('processor') == 'text_json_diff'

    for bad in ('../../x', '/etc/x', 'a/b', 'a\\b', '..', 'a.b', '', ' ', 'a\n', ['restock_diff'], {'a': 1}, 5):
        watch = datastore.rehydrate_entity(str(uuid_builder.uuid4()), {'url': watch_url, 'processor': bad})
        assert watch.get('processor') == 'text_json_diff', f"{bad!r} must not be kept"

    uuid = str(uuid_builder.uuid4())
    buf = io.BytesIO()
    with ZipFile(buf, 'w', ZIP_DEFLATED) as zf:
        zf.writestr(f"{uuid}/watch.json", json.dumps({'url': watch_url, 'processor': 'not_installed_processor', 'paused': True}))
        zf.writestr(f"{uuid}/history-not_installed_processor.txt", "1700000000,snap.txt\n")
        zf.writestr(f"{uuid}/snap.txt", "snapshot")
    try:
        _restore_zip_and_wait(client, datastore, buf.getvalue(), uuid)
        watch = datastore.data['watching'][uuid]
        assert watch.get('processor') == 'not_installed_processor'
        assert list(watch.history.keys()) == ['1700000000']
    finally:
        delete_all_watches(client)


def test_static_watch_files_are_only_read_from_a_watch_directory(client, live_server, measure_memory_usage, datastore_path):
    """GHSA-c329-wwfv-mpx9: /static/screenshot/<uuid> and /static/visual_selector_data/<uuid> put what was asked for
    into a path under the datastore. "." was the datastore itself, ".." the directory above it, and on Windows a
    backslash or a drive letter leaves the datastore altogether. Only the UUID of a watch is answered."""
    import ntpath
    datastore = live_server.app.config['DATASTORE']
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True})
    watch = datastore.data['watching'][uuid]
    os.makedirs(watch.data_dir, exist_ok=True)

    # The files of the watch, and the same names where no watch is
    for directory, marker in ((watch.data_dir, b'OF-THE-WATCH'), (datastore_path, b'NOT-OF-A-WATCH')):
        for name in ('last-screenshot.png', 'last-error-screenshot.png', 'elements.deflate'):
            with open(os.path.join(directory, name), 'wb') as f:
                f.write(marker)

    for path in (f'/static/screenshot/{uuid}', f'/static/screenshot/{uuid}?error_screenshot=1', f'/static/visual_selector_data/{uuid}'):
        res = client.get(path)
        assert res.status_code == 200 and res.data == b'OF-THE-WATCH', path

    not_a_watch = ('%2e', '%2e%2e', '%5C%5Chost.invalid%5Cshare', '..%5Coutside', 'C:%5Cdatastore', 'not-a-watch')
    for group in ('screenshot', 'visual_selector_data'):
        for name in not_a_watch:
            res = client.get(f'/static/{group}/{name}')
            assert res.status_code == 404, f"/static/{group}/{name} is no watch"
            assert b'NOT-OF-A-WATCH' not in res.data

    # What the names above are on Windows, where this cannot be run: a path that has left the datastore
    assert ntpath.join('C:\\datastore', '\\\\host.invalid\\share') == '\\\\host.invalid\\share'
