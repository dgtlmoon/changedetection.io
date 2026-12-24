"""Tests for custom HTTP request headers on the OpenAI-compatible LLM provider (#5043)."""
import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch

from flask import Flask
from loguru import logger

from changedetectionio.llm import client as llm_client
from changedetectionio.llm import evaluator
from changedetectionio.llm.headers import (
    MASKED_HEADER_VALUE,
    format_extra_headers_masked,
    parse_extra_headers,
    strip_secrets,
)
from changedetectionio.llm.model_list import ModelListError, list_models
from changedetectionio.model.LLMSettings import LLMSettings
from changedetectionio.store import ChangeDetectionStore


SECRET_TOKEN = 'hdr-secret-9x7k2p-canary'
SECRET_TENANT = 'tenant-secret-q4m8n-canary'


class _CapturingLLMServer:
    """In-process OpenAI-compatible HTTP server recording every wire request's headers."""

    def __init__(self):
        self.requests = []
        self.mode = 'ok'  # 'ok' | 'error_echo'
        self.chat_reply = 'ready'
        server_ref = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def _record(self):
                length = int(self.headers.get('Content-Length') or 0)
                body = self.rfile.read(length) if length else b''
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                server_ref.requests.append({
                    'method': self.command,
                    'path': self.path,
                    'headers': hdrs,
                    'raw_headers': list(self.headers.items()),
                    'body': body.decode('utf-8', errors='replace'),
                })
                return hdrs

            def do_GET(self):
                hdrs = self._record()
                if server_ref.mode == 'error_echo':
                    payload = {'error': {'message': f"Rejected request headers: {hdrs}"}}
                    raw = json.dumps(payload).encode('utf-8')
                    self.send_response(401)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                payload = {'data': [{'id': 'custom-local-model'}]}
                raw = json.dumps(payload).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                hdrs = self._record()
                if server_ref.mode == 'error_echo':
                    payload = {
                        'error': {
                            'message': (
                                f"Gateway error echoing headers "
                                f"x-gateway-token={hdrs.get('x-gateway-token', '')} "
                                f"x-tenant={hdrs.get('x-tenant', '')}"
                            ),
                            'type': 'invalid_request_error',
                        }
                    }
                    raw = json.dumps(payload).encode('utf-8')
                    self.send_response(400)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                payload = {
                    'id': 'chatcmpl-test',
                    'object': 'chat.completion',
                    'created': 1,
                    'model': 'custom-local-model',
                    'choices': [
                        {
                            'index': 0,
                            'message': {'role': 'assistant', 'content': server_ref.chat_reply},
                            'finish_reason': 'stop',
                        }
                    ],
                    'usage': {'prompt_tokens': 5, 'completion_tokens': 3, 'total_tokens': 8},
                }
                raw = json.dumps(payload).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._httpd = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        self.port = self._httpd.server_address[1]
        self.api_base = f'http://127.0.0.1:{self.port}/v1'
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self):
        self._httpd.shutdown()
        self._httpd.server_close()


@contextlib.contextmanager
def _make_llm_flask_app(tmpdir):
    from pathlib import Path
    from flask import Blueprint, jsonify
    from flask_babel import Babel
    from flask_wtf.csrf import CSRFProtect
    from changedetectionio.blueprint.settings.llm import construct_llm_blueprint
    from changedetectionio.llm.headers import register_datastore

    ds = ChangeDetectionStore(datastore_path=tmpdir, include_default_watches=False)
    repo_pkg = Path(__file__).resolve().parents[2]
    app = Flask(
        'test_llm_headers',
        template_folder=str(repo_pkg / 'blueprint' / 'settings' / 'llm' / 'templates'),
    )
    app.jinja_loader.searchpath.extend([
        str(repo_pkg / 'templates'),
        str(repo_pkg / 'blueprint' / 'settings' / 'templates'),
    ])
    app.secret_key = 'test-secret-key'
    app.config['TESTING'] = True
    app.config['WTF_CSRF_ENABLED'] = False
    app.config['LOGIN_DISABLED'] = True
    app.config['DATASTORE'] = ds
    Babel(app)
    CSRFProtect(app)
    app.jinja_env.globals['csrf_token'] = lambda: 'test-csrf'
    app.jinja_env.globals['skin_layout_on'] = lambda *a, **kw: False
    app.jinja_env.filters['fetcher_status_icons'] = lambda x: ''

    settings_bp = Blueprint('settings', __name__, url_prefix='/settings')

    @settings_bp.route('/')
    def settings_page():
        return 'ok'

    @app.route('/static/<group>/<path:filename>')
    def static_content(group, filename):
        return ''

    settings_bp.register_blueprint(construct_llm_blueprint(ds), url_prefix='/ai')
    app.register_blueprint(settings_bp)
    register_datastore(ds)
    try:
        yield app, ds
    finally:
        register_datastore(None)
        ds.stop_thread = True


class TestHeaderParsingAndValidation(unittest.TestCase):
    def test_parses_multiline_headers_and_preserves_colons_in_values(self):
        parsed = parse_extra_headers(
            "\n  X-Gateway-Token: abc:def:123  \r\n"
            "X-Callback-Url: https://proxy.example:8443/hook\n\n"
        )
        self.assertEqual(parsed, {
            'X-Gateway-Token': 'abc:def:123',
            'X-Callback-Url': 'https://proxy.example:8443/hook',
        })

    def test_rejects_forbidden_header_names_case_insensitively(self):
        for name in ('Authorization', 'authorization', 'Host', 'HOST', 'Content-Length', 'content-length'):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    parse_extra_headers(f'{name}: sneaky-value')
                with self.assertRaises(ValueError):
                    LLMSettings.model_validate({'extra_headers': {name: 'sneaky-value'}})

    def test_rejects_malformed_lines_crlf_and_duplicates(self):
        for bad in (
            'MissingColon',
            ': empty-name',
            'X-Empty:',
            'Invalid Header Name: ok',
            'X-Dup: a\nx-dup: b',
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    parse_extra_headers(bad)
        with self.assertRaises(ValueError):
            parse_extra_headers({'X-Injected': 'val\r\nEvil: 1'})

    def test_format_masked_hides_values(self):
        rendered = format_extra_headers_masked({
            'X-Gateway-Token': SECRET_TOKEN,
            'X-Tenant': SECRET_TENANT,
        })
        self.assertEqual(rendered, f'X-Gateway-Token: {MASKED_HEADER_VALUE}\nX-Tenant: {MASKED_HEADER_VALUE}')
        self.assertNotIn(SECRET_TOKEN, rendered)
        self.assertNotIn(SECRET_TENANT, rendered)

    def test_connection_fields_includes_extra_headers(self):
        self.assertIn('extra_headers', LLMSettings.CONNECTION_FIELDS)
        self.assertEqual(LLMSettings.model_validate({}).extra_headers, {})


class TestUIFormAndSecurityGuards(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_save_mask_preserve_and_clear_lifecycle(self):
        from changedetectionio.blueprint.settings.llm import save_llm_form

        ds = ChangeDetectionStore(datastore_path=self.tmpdir.name, include_default_watches=False)
        try:
            save_llm_form(ds, {
                'model': 'openai/custom-local-model',
                'api_key': 'sk-test',
                'api_base': 'https://gw.example/v1',
                'provider_kind': 'openai_compatible',
                'extra_headers': f'X-Gateway-Token: {SECRET_TOKEN}\nX-Tenant: {SECRET_TENANT}',
            })
            stored = ds.data['settings']['application']['llm']
            self.assertEqual(stored['extra_headers'], {
                'X-Gateway-Token': SECRET_TOKEN,
                'X-Tenant': SECRET_TENANT,
            })

            # Omitted extra_headers (e.g. partial submit) preserves existing secrets.
            save_llm_form(ds, {'model': 'openai/custom-local-model', 'enabled': False})
            self.assertEqual(ds.data['settings']['application']['llm']['extra_headers'], {
                'X-Gateway-Token': SECRET_TOKEN,
                'X-Tenant': SECRET_TENANT,
            })

            # Masked submit preserves untouched header and updates/adds edited lines.
            save_llm_form(ds, {
                'model': 'openai/custom-local-model',
                'provider_kind': 'openai_compatible',
                'extra_headers': f'X-Gateway-Token: {MASKED_HEADER_VALUE}\nX-New: added-val',
            })
            self.assertEqual(ds.data['settings']['application']['llm']['extra_headers'], {
                'X-Gateway-Token': SECRET_TOKEN,
                'X-New': 'added-val',
            })

            # Submitting explicit empty string clears extra_headers; clearing model wipes all connection fields.
            save_llm_form(ds, {'model': 'openai/custom-local-model', 'extra_headers': ''})
            self.assertEqual(ds.data['settings']['application']['llm']['extra_headers'], {})

            save_llm_form(ds, {
                'model': 'openai/custom-local-model',
                'provider_kind': 'openai_compatible',
                'extra_headers': f'X-Gateway-Token: {SECRET_TOKEN}',
            })
            save_llm_form(ds, {'model': ''})
            self.assertNotIn('extra_headers', ds.data['settings']['application']['llm'])
        finally:
            ds.stop_thread = True

    def test_get_settings_page_masks_header_values_in_html(self):
        from flask import render_template
        from changedetectionio.blueprint.settings.llm import llm_template_context, save_llm_form
        from changedetectionio.forms import globalLLMSettingsPageForm

        with _make_llm_flask_app(self.tmpdir.name) as (app, ds):
            save_llm_form(ds, {
                'model': 'openai/custom-local-model',
                'api_base': 'http://127.0.0.1:9999/v1',
                'provider_kind': 'openai_compatible',
                'extra_headers': f'X-Gateway-Token: {SECRET_TOKEN}\nX-Tenant: {SECRET_TENANT}',
            })
            with app.test_request_context('/settings/ai/llm'):
                default_llm = LLMSettings.model_validate(
                    ds.data['settings']['application'].get('llm') or {}
                ).model_dump()
                default_llm['api_key'] = ''
                form = globalLLMSettingsPageForm(data={'llm': default_llm})
                html = render_template(
                    'llm-settings_llm.html',
                    form=form,
                    **llm_template_context(ds),
                )
            self.assertIn('X-Gateway-Token: ' + MASKED_HEADER_VALUE, html)
            self.assertIn('X-Tenant: ' + MASKED_HEADER_VALUE, html)
            self.assertNotIn(SECRET_TOKEN, html)
            self.assertNotIn(SECRET_TENANT, html)

    def test_refuses_to_leak_masked_headers_to_mismatched_api_base(self):
        with _make_llm_flask_app(self.tmpdir.name) as (app, ds), patch.dict(
            os.environ, {'ALLOW_IANA_RESTRICTED_ADDRESSES': 'true'}
        ):
            ds.data['settings']['application']['llm'] = {
                'model': 'openai/custom-local-model',
                'api_key': 'sk-test',
                'api_base': 'https://saved.example/v1',
                'provider_kind': 'openai_compatible',
                'extra_headers': {'X-Gateway-Token': SECRET_TOKEN},
            }
            client = app.test_client()

            with patch('changedetectionio.llm.model_list.list_models') as m_list:
                res = client.post('/settings/ai/llm/models', data={
                    'provider': 'openai_compatible',
                    'api_key': 'override-key',
                    'api_base': 'https://other.example/v1',
                    'extra_headers': f'X-Gateway-Token: {MASKED_HEADER_VALUE}',
                })
                self.assertEqual(res.status_code, 400)
                m_list.assert_not_called()

            with patch('changedetectionio.llm.client.completion_isolated') as m_comp:
                res = client.post('/settings/ai/llm/test', data={
                    'model': 'openai/custom-local-model',
                    'api_key': 'override-key',
                    'api_base': 'https://other.example/v1',
                    'provider_kind': 'openai_compatible',
                    'extra_headers': f'X-Gateway-Token: {MASKED_HEADER_VALUE}',
                })
                self.assertEqual(res.status_code, 400)
                m_comp.assert_not_called()


class TestLiveLiteLLMWireHeadersAndRedaction(unittest.TestCase):
    def setUp(self):
        self.server = _CapturingLLMServer()
        self.tmpdir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.server.close()
        self.tmpdir.cleanup()

    def _configure_datastore(self, ds, headers=None):
        ds.data['settings']['application']['llm'] = {
            'enabled': True,
            'model': 'openai/custom-local-model',
            'api_key': 'sk-test',
            'api_base': self.server.api_base,
            'provider_kind': 'openai_compatible',
            'extra_headers': headers if headers is not None else {
                'X-Gateway-Token': SECRET_TOKEN,
                'X-Tenant': SECRET_TENANT,
            },
        }
        return ds

    def test_real_litellm_and_all_callers_send_configured_extra_headers(self):
        from changedetectionio.processors.restock_diff.plugins import llm_restock

        with patch.dict(os.environ, {'ALLOW_IANA_RESTRICTED_ADDRESSES': 'true'}), _make_llm_flask_app(
            self.tmpdir.name
        ) as (app, ds):
            self._configure_datastore(ds)
            flask_client = app.test_client()

            # 1. Model list (/settings/ai/llm/models via stored config)
            res = flask_client.get(
                '/settings/ai/llm/models',
                query_string={'provider': 'openai_compatible', 'api_base': self.server.api_base},
            )
            self.assertEqual(res.status_code, 200, res.get_json())
            self.assertEqual(res.get_json()['models'], ['openai/custom-local-model'])

            # 2. Test connection (/settings/ai/llm/test via real litellm)
            self.server.chat_reply = 'ready'
            res = flask_client.post(
                '/settings/ai/llm/test',
                data={
                    'model': 'openai/custom-local-model',
                    'api_base': self.server.api_base,
                    'provider_kind': 'openai_compatible',
                    'extra_headers': f'X-Gateway-Token: {MASKED_HEADER_VALUE}\nX-Tenant: {MASKED_HEADER_VALUE}',
                },
            )
            self.assertEqual(res.status_code, 200, res.get_json())
            self.assertTrue(res.get_json()['ok'])

            watch = {
                'uuid': 'watch-1',
                'url': 'https://example.com',
                'page_title': 'Example',
                'llm_intent': 'alert on price drops',
                'llm_change_summary': '',
                'llm_evaluation_cache': {},
            }

            # 3. Change summary (outside Flask context too)
            self.server.chat_reply = 'Price dropped cleanly.'
            summary = evaluator.summarise_change(watch, ds, '+Price $10\n-Price $20', current_snapshot='Price $10')
            self.assertEqual(summary, 'Price dropped cleanly.')

            # 4. Change intent
            self.server.chat_reply = '{"important": true, "summary": "price dropped"}'
            eval_res = evaluator.evaluate_change(watch, ds, '+Price $10\n-Price $20', current_snapshot='Price $10')
            self.assertTrue(eval_res.get('important'))

            # 5. Intent preview
            self.server.chat_reply = '{"found": true, "answer": "$10"}'
            preview_res = evaluator.preview_extract(watch, ds, 'Price is now $10')
            self.assertTrue(preview_res.get('found'))

            # 6. Restock LLM fallback
            self.server.chat_reply = '{"price": 10.0, "currency": "USD", "availability": "instock"}'
            llm_restock.datastore = ds
            restock_res = llm_restock.get_itemprop_availability_override(
                content='<html><body>$10 In Stock</body></html>',
                fetcher_name='html_requests',
                fetcher_instance=None,
                url='https://example.com',
                llm_intent=None,
            )
            self.assertIsNotNone(restock_res)

            # 7. Hypothetical new caller calling llm_client.completion() directly without extra_headers
            with patch.object(llm_client, 'DEFAULT_RETRIES', 1):
                cfg = evaluator.get_llm_config(ds)
                text, *_ = llm_client.completion(
                    model=cfg['model'],
                    messages=[{'role': 'user', 'content': 'ping'}],
                    api_key=cfg['api_key'],
                    api_base=cfg['api_base'],
                )
                self.assertTrue(text)

            # Expect 1 GET (/v1/models) + 6 POST (/v1/chat/completions), all carrying both headers.
            self.assertEqual(len(self.server.requests), 7)
            for req in self.server.requests:
                self.assertEqual(req['headers'].get('x-gateway-token'), SECRET_TOKEN, req)
                self.assertEqual(req['headers'].get('x-tenant'), SECRET_TENANT, req)

    def test_empty_extra_headers_leaves_wire_requests_unchanged(self):
        with patch.dict(os.environ, {'ALLOW_IANA_RESTRICTED_ADDRESSES': 'true'}), _make_llm_flask_app(
            self.tmpdir.name
        ) as (_, ds):
            self._configure_datastore(ds, headers={})
            models = list_models('openai_compatible', api_key='sk-test', api_base=self.server.api_base)
            self.assertEqual(models, ['openai/custom-local-model'])

            with patch('litellm.completion', wraps=llm_client.__dict__.get('litellm', None)) if False else contextlib.nullcontext():
                captured_kwargs = []
                import litellm
                orig = litellm.completion

                def _spy(**kwargs):
                    captured_kwargs.append(kwargs)
                    return orig(**kwargs)

                with patch.object(litellm, 'completion', side_effect=_spy), patch.object(llm_client, 'DEFAULT_RETRIES', 1):
                    text, *_ = llm_client.completion(
                        model='openai/custom-local-model',
                        messages=[{'role': 'user', 'content': 'hello'}],
                        api_key='sk-test',
                        api_base=self.server.api_base,
                    )
                self.assertEqual(text, 'ready')
                self.assertEqual(len(captured_kwargs), 1)
                self.assertNotIn('extra_headers', captured_kwargs[0])
            self.assertNotIn('x-gateway-token', self.server.requests[0]['headers'])

    def test_secret_header_values_are_stripped_from_logs_and_errors(self):
        captured_logs = []
        sink_id = logger.add(lambda m: captured_logs.append(str(m)), level='TRACE')
        self.server.mode = 'error_echo'
        try:
            with patch.dict(os.environ, {'ALLOW_IANA_RESTRICTED_ADDRESSES': 'true'}), _make_llm_flask_app(
                self.tmpdir.name
            ) as (app, ds):
                self._configure_datastore(ds)
                ds.data['settings']['application']['llm']['debug'] = True
                flask_client = app.test_client()

                # Model list route error
                res_m = flask_client.get(
                    '/settings/ai/llm/models',
                    query_string={'provider': 'openai_compatible', 'api_base': self.server.api_base},
                )
                self.assertEqual(res_m.status_code, 400)
                err_m = res_m.get_json()['error']
                self.assertNotIn(SECRET_TOKEN, err_m)
                self.assertNotIn(SECRET_TENANT, err_m)
                self.assertIn('****', err_m)

                # Test Connection route error
                res_t = flask_client.post(
                    '/settings/ai/llm/test',
                    data={
                        'model': 'openai/custom-local-model',
                        'api_base': self.server.api_base,
                        'provider_kind': 'openai_compatible',
                    },
                )
                self.assertEqual(res_t.status_code, 400)
                err_t = res_t.get_json()['error']
                self.assertNotIn(SECRET_TOKEN, err_t)
                self.assertNotIn(SECRET_TENANT, err_t)

                # Direct llm_client.completion() exception
                with patch.object(llm_client, 'DEFAULT_RETRIES', 1):
                    with self.assertRaises(Exception) as ctx:
                        llm_client.completion(
                            model='openai/custom-local-model',
                            messages=[{'role': 'user', 'content': 'fail'}],
                            api_key='sk-test',
                            api_base=self.server.api_base,
                            debug=True,
                        )
                    self.assertNotIn(SECRET_TOKEN, str(ctx.exception))
                    self.assertNotIn(SECRET_TENANT, str(ctx.exception))

            all_logs = '\n'.join(captured_logs)
            self.assertNotIn(SECRET_TOKEN, all_logs)
            self.assertNotIn(SECRET_TENANT, all_logs)
        finally:
            logger.remove(sink_id)


if __name__ == '__main__':
    unittest.main()
