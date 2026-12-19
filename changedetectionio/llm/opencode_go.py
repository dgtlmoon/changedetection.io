"""OpenCode Go endpoint detection and request-header derivation."""
import hashlib
from urllib.parse import urlparse

from changedetectionio import __version__

PROVIDER_KIND = 'opencode_go'
DEFAULT_API_BASE = 'https://opencode.ai/inference/go/openai/v1'


def is_opencode_go(llm_cfg: dict | None) -> bool:
    """True for the UI preset or an env-configured Go OpenAI-compatible endpoint."""
    llm_cfg = llm_cfg or {}
    if llm_cfg.get('provider_kind') == PROVIDER_KIND:
        return True
    base = (llm_cfg.get('api_base') or '').strip()
    if not base:
        return False
    parsed = urlparse(base)
    return parsed.hostname == 'opencode.ai' and parsed.path.rstrip('/').startswith('/inference/go')


def build_headers(datastore, llm_cfg: dict, watch=None, purpose='general', scope=None):
    """Return stable per-scope Go headers, or None for every other provider."""
    if not is_opencode_go(llm_cfg):
        return None
    if scope is None:
        scope = (watch or {}).get('uuid', '')
    seed = f"{datastore.data.get('app_guid', '')}:{scope}:{purpose}"
    session = 'ses_' + hashlib.sha256(seed.encode()).hexdigest()[:24]
    return {
        'x-opencode-session': session,
        'User-Agent': f'changedetection.io/{__version__}',
    }


def completion_kwargs(datastore, llm_cfg: dict, watch=None, purpose='general', scope=None) -> dict:
    """Only Go requests receive extra_headers; existing providers and test doubles see no new kwarg."""
    headers = build_headers(datastore, llm_cfg, watch=watch, purpose=purpose, scope=scope)
    return {'extra_headers': headers} if headers else {}
