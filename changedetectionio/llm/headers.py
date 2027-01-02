"""Parsing, validation, masking, and redaction for custom LLM request headers."""
from contextlib import contextmanager
from contextvars import ContextVar
import logging
import os
import re
import threading
from typing import Iterable, Mapping
from urllib.parse import quote
import weakref

FORBIDDEN_HEADER_NAMES = frozenset({'authorization', 'host', 'content-length'})
MASKED_HEADER_VALUE = '********'
MASKED_LOG_VALUE = '****'

# HTTP field-name token characters per RFC 9110 section 5.6.2.
_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")

_active_datastore_ref = None
_datastore_ctx: ContextVar = ContextVar('changedetectionio_llm_datastore', default=None)

_secrets_lock = threading.Lock()
_active_header_secrets: list[dict[str, str]] = []
_active_extra_secrets: list[set[str]] = []
_filter_installed = False


class _SecretScrubbingFilter(logging.Filter):
    def filter(self, record):
        with _secrets_lock:
            active = bool(_active_header_secrets or _active_extra_secrets)
        if not active:
            return True
        msg = record.getMessage()
        scrubbed = strip_secrets(msg)
        if scrubbed != msg:
            record.msg = scrubbed
            record.args = ()
        return True


def install_secret_log_filter() -> None:
    """Attach a lightweight filter to HTTP/LLM stdlib loggers so header secrets never propagate."""
    global _filter_installed
    if _filter_installed:
        return
    flt = _SecretScrubbingFilter()
    for logger_name in (
        '',
        'LiteLLM',
        'litellm',
        'litellm.utils',
        'litellm.router',
        'openai',
        'httpx',
        'httpcore',
        'urllib3',
    ):
        logging.getLogger(logger_name).addFilter(flt)
    _filter_installed = True


def register_datastore(datastore) -> None:
    """Record the active datastore so llm/client.py can resolve headers in one place."""
    global _active_datastore_ref
    if datastore is None:
        _active_datastore_ref = None
        _datastore_ctx.set(None)
        return
    try:
        _active_datastore_ref = weakref.ref(datastore)
    except TypeError:
        pass
    _datastore_ctx.set(datastore)


def _get_active_datastore(datastore=None):
    if datastore is not None:
        return datastore
    ctx_ds = _datastore_ctx.get()
    if ctx_ds is not None:
        return ctx_ds
    try:
        from flask import current_app, has_app_context
        if has_app_context():
            app_ds = current_app.config.get('DATASTORE')
            if app_ds is not None:
                return app_ds
    except Exception:
        pass
    if _active_datastore_ref is not None:
        return _active_datastore_ref()
    return None


def _validate_header_entry(name: str, value: str, line_prefix: str = '') -> tuple[str, str]:
    clean_name = name.strip()
    clean_value = value.strip()
    if not clean_name:
        raise ValueError(f"{line_prefix}Header name cannot be empty.")
    if any(ch in clean_name for ch in ('\r', '\n', '\0')) or not _HEADER_NAME_RE.match(clean_name):
        raise ValueError(f"{line_prefix}Invalid HTTP header name '{clean_name}'.")
    if clean_name.lower() in FORBIDDEN_HEADER_NAMES:
        raise ValueError(f"{line_prefix}Header '{clean_name}' cannot be overridden.")
    if not clean_value:
        raise ValueError(f"{line_prefix}Header '{clean_name}' value cannot be empty.")
    if any(ch in clean_value for ch in ('\r', '\n', '\0')):
        raise ValueError(f"{line_prefix}Header '{clean_name}' value contains invalid control characters.")
    return clean_name, clean_value


def parse_extra_headers(raw, existing: Mapping[str, str] | None = None) -> dict[str, str]:
    """
    Parse and validate `Name: value` lines (or a mapping) into a header dict.

    When *existing* is provided, any line/entry whose value is
    `MASKED_HEADER_VALUE` preserves the stored value for that header name.
    """
    if raw is None or raw == '' or raw == {}:
        return {}

    existing_ci = {
        str(k).strip().lower(): str(v)
        for k, v in (existing or {}).items()
        if str(k).strip()
    }

    entries: list[tuple[str, str, str]] = []
    if isinstance(raw, Mapping):
        for k, v in raw.items():
            if not isinstance(k, str) or not isinstance(v, str):
                raise ValueError("Extra request headers must map string names to string values.")
            entries.append((k, v, ''))
    elif isinstance(raw, str):
        for idx, line in enumerate(raw.splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            if ':' not in stripped:
                raise ValueError(f"Line {idx} is missing a ':' separator.")
            name, value = stripped.split(':', 1)
            entries.append((name, value, f"Line {idx}: "))
    else:
        raise ValueError("Extra request headers must be a string or mapping.")

    parsed: dict[str, str] = {}
    seen_lower: set[str] = set()
    for raw_name, raw_value, prefix in entries:
        name, value = _validate_header_entry(raw_name, raw_value, line_prefix=prefix)
        lower_name = name.lower()
        if lower_name in seen_lower:
            raise ValueError(f"{prefix}Duplicate header '{name}'.")
        if existing is not None and value == MASKED_HEADER_VALUE and lower_name in existing_ci:
            value = existing_ci[lower_name]
        seen_lower.add(lower_name)
        parsed[name] = value

    return parsed


def contains_masked_header_placeholder(raw) -> bool:
    """True when submitted header text or dict contains a masked sentinel value."""
    if not raw:
        return False
    if isinstance(raw, Mapping):
        return any(isinstance(v, str) and v.strip() == MASKED_HEADER_VALUE for v in raw.values())
    if isinstance(raw, str):
        for line in raw.splitlines():
            stripped = line.strip()
            if not stripped or ':' not in stripped:
                continue
            _, value = stripped.split(':', 1)
            if value.strip() == MASKED_HEADER_VALUE:
                return True
    return False


def format_extra_headers_masked(headers: Mapping[str, str] | None) -> str:
    """Render headers as `Name: ********` lines so secret values never reach HTML."""
    if not headers:
        return ''
    return '\n'.join(f"{name}: {MASKED_HEADER_VALUE}" for name in headers)


@contextmanager
def active_secret_scope(
    headers: Mapping[str, str] | None = None,
    extra_secrets: Iterable[str] | None = None,
):
    """Temporarily register secret header values for log/error redaction on any thread."""
    install_secret_log_filter()
    hdr_copy = {str(k): str(v) for k, v in (headers or {}).items() if v}
    sec_set = {
        str(s) for s in (extra_secrets or ())
        if s and str(s) not in (MASKED_HEADER_VALUE, MASKED_LOG_VALUE)
    }
    with _secrets_lock:
        _active_header_secrets.append(hdr_copy)
        _active_extra_secrets.append(sec_set)
    try:
        yield
    finally:
        with _secrets_lock:
            _active_header_secrets.remove(hdr_copy)
            _active_extra_secrets.remove(sec_set)


def collect_secret_values(
    headers: Mapping[str, str] | None = None,
    *extra_secret_sources,
) -> set[str]:
    """Gather secret strings from header mappings and optional literal secret values."""
    secrets: set[str] = set()
    if headers:
        for v in headers.values():
            if isinstance(v, str) and v and v not in (MASKED_HEADER_VALUE, MASKED_LOG_VALUE):
                secrets.add(v)
    for src in extra_secret_sources:
        if isinstance(src, Mapping):
            for v in src.values():
                if isinstance(v, str) and v and v not in (MASKED_HEADER_VALUE, MASKED_LOG_VALUE):
                    secrets.add(v)
        elif isinstance(src, (list, tuple, set, frozenset)):
            secrets |= collect_secret_values(None, *src)
        elif isinstance(src, str) and src and src not in (MASKED_HEADER_VALUE, MASKED_LOG_VALUE):
            secrets.add(src)
    return secrets


def strip_secrets(
    text: str,
    secrets: Iterable[str] | None = None,
    headers: Mapping[str, str] | None = None,
) -> str:
    """Replace any configured header values or secret tokens in *text* with ****."""
    if not text or not isinstance(text, str):
        return text

    combined_headers: dict[str, str] = {}
    combined_secrets: set[str] = set()

    with _secrets_lock:
        for hmap in _active_header_secrets:
            combined_headers.update(hmap)
        for sset in _active_extra_secrets:
            combined_secrets.update(sset)

    if headers:
        for k, v in headers.items():
            if isinstance(k, str) and isinstance(v, str) and v:
                combined_headers[k] = v

    if secrets:
        for s in secrets:
            if isinstance(s, str) and s and s not in (MASKED_HEADER_VALUE, MASKED_LOG_VALUE):
                combined_secrets.add(s)

    for v in combined_headers.values():
        if v and v not in (MASKED_HEADER_VALUE, MASKED_LOG_VALUE):
            combined_secrets.add(v)

    replacements: set[str] = set()
    for name, value in combined_headers.items():
        if not value or value in (MASKED_HEADER_VALUE, MASKED_LOG_VALUE):
            continue
        # Scrub short values only when formatted as a header entry so unrelated digits aren't masked.
        for pattern in (
            f"{name}: {value}",
            f"{name}:{value}",
            f"'{name}': '{value}'",
            f'"{name}": "{value}"',
            f"{name}={value}",
        ):
            text = text.replace(pattern, pattern.replace(value, MASKED_LOG_VALUE))
        if len(value) >= 3:
            replacements.add(value)
            replacements.add(quote(value, safe=''))
            escaped = repr(value)[1:-1]
            if escaped != value:
                replacements.add(escaped)

    for secret in combined_secrets:
        if len(secret) >= 3:
            replacements.add(secret)
            replacements.add(quote(secret, safe=''))
            escaped = repr(secret)[1:-1]
            if escaped != secret:
                replacements.add(escaped)

    for token in sorted(replacements, key=len, reverse=True):
        text = text.replace(token, MASKED_LOG_VALUE)

    return text


def scrub_exception_secrets(
    exc: BaseException,
    secrets: Iterable[str] | None = None,
    headers: Mapping[str, str] | None = None,
) -> None:
    """Scrub secret values in-place on an exception and its causal chain before logging or re-raising."""
    visited: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in visited:
        visited.add(id(current))
        if getattr(current, 'args', None):
            current.args = tuple(
                strip_secrets(a, secrets=secrets, headers=headers) if isinstance(a, str) else a
                for a in current.args
            )
        for attr in ('message', 'msg'):
            val = getattr(current, attr, None)
            if isinstance(val, str):
                try:
                    setattr(current, attr, strip_secrets(val, secrets=secrets, headers=headers))
                except Exception:
                    pass
        current = current.__cause__ or current.__context__


def get_configured_extra_headers(
    model: str | None = None,
    api_base: str | None = None,
    datastore=None,
) -> dict[str, str]:
    """
    Return configured custom request headers when the request targets the saved
    OpenAI-compatible endpoint, or {} otherwise.
    """
    # Env-var configuration overrides DB provider settings completely.
    if os.getenv('LLM_MODEL', '').strip():
        return {}

    ds = _get_active_datastore(datastore)
    if ds is None:
        return {}

    try:
        stored = ds.data['settings']['application'].get('llm') or {}
    except (KeyError, TypeError, AttributeError):
        return {}

    if not stored:
        return {}

    raw_headers = stored.get('extra_headers')
    if not raw_headers:
        return {}

    provider_kind = (stored.get('provider_kind') or '').strip()
    if provider_kind and provider_kind != 'openai_compatible':
        return {}

    stored_model = (stored.get('model') or '').strip()
    if model is not None and stored_model and model.strip() != stored_model:
        return {}

    stored_base = (stored.get('api_base') or '').strip().rstrip('/')
    req_base = (api_base or '').strip().rstrip('/')
    if req_base != stored_base:
        return {}

    try:
        return parse_extra_headers(raw_headers)
    except ValueError:
        return {}
