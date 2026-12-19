"""OpenCode Go provider preset and session-header tests; no live API calls."""
from types import SimpleNamespace

from changedetectionio import __version__


def _datastore():
    return SimpleNamespace(data={
        'app_guid': 'test-install-guid',
        'settings': {'application': {}},
    })


def _patch_llm_settings(monkeypatch):
    import sys
    from types import ModuleType

    settings = SimpleNamespace(
        enabled=True,
        max_input_chars=100000,
        change_summary_default='',
        max_summary_tokens=1000,
        thinking_budget=0,
        debug=False,
        restock_use_fallback_extract=True,
    )
    fake_model = ModuleType('changedetectionio.model.LLMSettings')
    fake_model.LLMSettings = SimpleNamespace(model_validate=lambda _cfg: settings)
    fake_model.LLM_DEFAULT_MAX_INPUT_CHARS = 100000
    fake_model.LLM_DEFAULT_MAX_SUMMARY_TOKENS = 1000
    fake_model.LLM_DEFAULT_THINKING_BUDGET = 0
    monkeypatch.setitem(sys.modules, 'changedetectionio.model.LLMSettings', fake_model)


def test_opencode_go_headers_are_stable_scoped_and_identify_client():
    from changedetectionio.llm.opencode_go import build_headers as _opencode_go_headers

    datastore = _datastore()
    cfg = {
        'provider_kind': 'opencode_go',
        'api_base': 'https://opencode.ai/inference/go/openai/v1',
    }
    watch = {'uuid': 'watch-one'}

    first = _opencode_go_headers(datastore, cfg, watch=watch, purpose='intent')
    assert first == _opencode_go_headers(datastore, cfg, watch=watch, purpose='intent')
    assert first['User-Agent'] == f'changedetection.io/{__version__}'
    assert first['x-opencode-session'].startswith('ses_')
    assert first['x-opencode-session'] != _opencode_go_headers(
        datastore, cfg, watch=watch, purpose='summary'
    )['x-opencode-session']
    assert first['x-opencode-session'] != _opencode_go_headers(
        datastore, cfg, watch={'uuid': 'watch-two'}, purpose='intent'
    )['x-opencode-session']


def test_opencode_go_host_detection_scopes_and_other_providers():
    from changedetectionio.llm.opencode_go import build_headers

    datastore = _datastore()
    env_cfg = {'api_base': 'https://opencode.ai/inference/go/openai/v1'}

    test_connection = build_headers(datastore, env_cfg, purpose='test-connection')
    assert test_connection == build_headers(datastore, env_cfg, purpose='test-connection')
    restock = build_headers(datastore, env_cfg, purpose='restock', scope='https://example.com/product')
    assert restock == build_headers(datastore, env_cfg, purpose='restock', scope='https://example.com/product')
    assert restock['x-opencode-session'] != test_connection['x-opencode-session']

    assert build_headers(datastore, {'provider_kind': 'openai', 'api_base': 'https://api.openai.com/v1'}) is None
    assert build_headers(datastore, {'api_base': 'https://opencode.ai/inference/v1'}) is None
    assert build_headers(datastore, {'api_base': 'https://example.com/inference/go/openai/v1'}) is None


def test_client_forwards_extra_headers_to_litellm(monkeypatch):
    import sys

    calls = []

    class FakeLitellm:
        class Timeout(Exception):  # noqa: N818 - mirrors litellm.Timeout
            pass

        class APIConnectionError(Exception):
            pass

        class BadRequestError(Exception):
            pass

        @staticmethod
        def completion(**kwargs):
            calls.append(kwargs)
            choice = SimpleNamespace(
                message=SimpleNamespace(content='ready'),
                finish_reason='stop',
            )
            usage = SimpleNamespace(prompt_tokens=2, completion_tokens=1, total_tokens=3)
            return SimpleNamespace(choices=[choice], usage=usage)

    monkeypatch.setitem(sys.modules, 'litellm', FakeLitellm)
    from changedetectionio.llm.client import completion

    headers = {'x-opencode-session': 'ses_test', 'User-Agent': 'changedetection.io/test'}
    result = completion(model='openai/kimi-k3', messages=[], extra_headers=headers)

    assert result == ('ready', 3, 2, 1)
    assert calls[0]['extra_headers'] is headers


def test_summary_passes_opencode_go_headers(monkeypatch):
    _patch_llm_settings(monkeypatch)

    from changedetectionio.llm import evaluator

    calls = []

    def fake_completion(**kwargs):
        calls.append(kwargs)
        return ('summary', 1, 1, 0)

    monkeypatch.setattr(evaluator.llm_client, 'completion', fake_completion)
    monkeypatch.setattr(evaluator, 'accumulate_global_tokens', lambda *args, **kwargs: None)
    datastore = _datastore()
    datastore.data['settings']['application']['llm'] = {
        'model': 'openai/kimi-k3',
        'provider_kind': 'opencode_go',
        'api_base': 'https://opencode.ai/inference/go/openai/v1',
        'api_key': 'oc_sk_test',
    }
    watch = {'uuid': 'watch-one', 'url': 'https://example.com', 'title': 'Example'}

    assert evaluator.summarise_change(watch, datastore, '-old\n+new') == 'summary'
    headers = calls[0].get('extra_headers')
    assert headers is not None
    assert headers['x-opencode-session'].startswith('ses_')
    assert headers['User-Agent'] == f'changedetection.io/{__version__}'


def test_preview_passes_opencode_go_headers(monkeypatch):
    _patch_llm_settings(monkeypatch)

    from changedetectionio.llm import evaluator

    calls = []

    def fake_completion(**kwargs):
        calls.append(kwargs)
        return ('{"found": true, "answer": "yes"}', 1, 1, 0)

    monkeypatch.setattr(evaluator.llm_client, 'completion', fake_completion)
    monkeypatch.setattr(evaluator, 'accumulate_global_tokens', lambda *args, **kwargs: None)
    datastore = _datastore()
    datastore.data['settings']['application']['llm'] = {
        'model': 'openai/kimi-k3',
        'provider_kind': 'opencode_go',
        'api_base': 'https://opencode.ai/inference/go/openai/v1',
        'api_key': 'oc_sk_test',
    }
    watch = {
        'uuid': 'watch-one',
        'url': 'https://example.com',
        'title': 'Example',
        'llm_intent': 'Is the price shown?',
    }

    assert evaluator.preview_extract(watch, datastore, 'Current page content') == {'found': True, 'answer': 'yes'}
    headers = calls[0].get('extra_headers')
    assert headers is not None
    assert headers['x-opencode-session'].startswith('ses_')


def test_intent_evaluation_passes_opencode_go_headers(monkeypatch):
    _patch_llm_settings(monkeypatch)

    from changedetectionio.llm import evaluator

    calls = []

    def fake_completion(**kwargs):
        calls.append(kwargs)
        return ('{"important": true, "summary": "Price dropped"}', 1, 1, 0)

    monkeypatch.setattr(evaluator.llm_client, 'completion', fake_completion)
    monkeypatch.setattr(evaluator, 'accumulate_global_tokens', lambda *args, **kwargs: None)
    datastore = _datastore()
    datastore.data['settings']['application']['llm'] = {
        'model': 'openai/kimi-k3',
        'provider_kind': 'opencode_go',
        'api_base': 'https://opencode.ai/inference/go/openai/v1',
        'api_key': 'oc_sk_test',
    }
    watch = {
        'uuid': 'watch-one',
        'url': 'https://example.com',
        'title': 'Example',
        'llm_intent': 'Notify when the price drops',
    }

    assert evaluator.evaluate_change(watch, datastore, '-$50\n+$40') == {
        'important': True,
        'summary': 'Price dropped',
    }
    headers = calls[0].get('extra_headers')
    assert headers is not None
    assert headers['x-opencode-session'].startswith('ses_')


def test_restock_passes_opencode_go_headers(monkeypatch):
    _patch_llm_settings(monkeypatch)

    from changedetectionio.llm import evaluator

    datastore = _datastore()
    datastore.data['settings']['application']['llm'] = {
        'model': 'openai/kimi-k3',
        'provider_kind': 'opencode_go',
        'api_base': 'https://opencode.ai/inference/go/openai/v1',
        'api_key': 'oc_sk_test',
    }
    calls = []

    def fake_completion(**kwargs):
        calls.append(kwargs)
        return ('{"price": 12.5, "currency": "EUR", "availability": "instock"}', 1, 1, 0)

    monkeypatch.setattr(evaluator.llm_client, 'completion', fake_completion)
    monkeypatch.setattr(evaluator, 'accumulate_global_tokens', lambda *args, **kwargs: None)
    monkeypatch.setattr(evaluator, '_runtime_llm_config', lambda _ds: datastore.data['settings']['application']['llm'])
    monkeypatch.setattr(evaluator, '_get_max_input_chars', lambda _ds: 10000)
    monkeypatch.setattr(evaluator, '_thinking_extra_body', lambda *args: None)
    monkeypatch.setattr(evaluator, 'resolve_llm_timeout', lambda _cfg: 30)

    from changedetectionio.processors.restock_diff.plugins import llm_restock

    monkeypatch.setattr(llm_restock, 'datastore', datastore)
    monkeypatch.setattr(llm_restock, 'build_restock_messages', lambda *args, **kwargs: [
        {'role': 'user', 'content': 'Product page'},
    ])
    llm_restock._LLM_RESULT_CACHE.clear()

    result = llm_restock.get_itemprop_availability_override(
        '<html>Product</html>', 'requests', None, 'https://example.com/product', ''
    )

    assert result['price'] == 12.5
    headers = calls[0].get('extra_headers')
    assert headers is not None
    assert headers['x-opencode-session'].startswith('ses_')
    assert headers['User-Agent'] == f'changedetection.io/{__version__}'


def test_connection_route_wires_opencode_go_headers():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[3] / 'changedetectionio' / 'blueprint' / 'settings' / 'llm' / '__init__.py').read_text()
    assert 'from changedetectionio.llm import opencode_go' in source
    assert "**opencode_go.completion_kwargs(datastore, llm_cfg, purpose='test-connection')" in source


def test_template_has_opencode_go_preset():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[3] / 'changedetectionio' / 'blueprint' / 'settings' / 'llm' / 'templates' / 'llm-settings_llm.html').read_text()
    assert '<option value="opencode_go">OpenCode Go</option>' in source
    assert "'opencode_go'" in source
    assert "opencode_go: 'https://opencode.ai/inference/go/openai/v1'" in source
    assert "provider === 'opencode_go'" in source
    assert "baseValue.includes('opencode.ai/inference/go')" in source
    assert 'opencode_go:' in source[source.index('const KEY_HINTS'):]


def test_readme_has_opencode_go_setup():
    from pathlib import Path

    import pytest

    readme = Path(__file__).resolve().parents[3] / 'README.md'
    if not readme.exists():
        pytest.skip('README.md is not copied into the runtime image')
    source = readme.read_text()
    assert '**OpenCode Go**' in source
    assert 'https://opencode.ai/inference/go/openai/v1' in source
    assert 'Models only' in source
    assert 'chat models' in source


def test_change_model_button_saves_selected_model():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[3] / 'changedetectionio' / 'blueprint' / 'settings' / 'llm' / 'templates' / 'llm-settings_llm.html').read_text()
    label = source.index("{{ _('Change model') }}")
    start = source.rfind('<button', 0, label)
    end = source.index('</button>', label)
    button = source[start:end]
    assert 'type="submit"' in button
    assert 'field.focus()' not in button
