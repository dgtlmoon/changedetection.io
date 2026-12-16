import functools
from flask import request, abort
from loguru import logger

@functools.cache
def build_merged_spec_dict():
    """
    Load the base OpenAPI spec and merge in any per-processor api.yaml extensions.

    Each processor can provide an api.yaml file alongside its __init__.py that defines
    additional schemas (e.g., processor_config_restock_diff). These are merged into
    WatchBase.properties so the spec accurately reflects what the API accepts.
    A processor_state_{name} schema is merged into Watch.properties as read-only, it
    documents what the get_api_watch_processor_state hook returns.

    Plugin processors (via pluggy) are also supported - they just need an api.yaml
    next to their processor module.

    Returns the merged dict (cached - do not mutate the returned value).
    """
    import os
    import yaml

    spec_path = os.path.join(os.path.dirname(__file__), '../../docs/api-spec.yaml')
    if not os.path.exists(spec_path):
        spec_path = os.path.join(os.path.dirname(__file__), '../docs/api-spec.yaml')

    with open(spec_path, 'r', encoding='utf-8') as f:
        spec_dict = yaml.safe_load(f)

    # The static spec's fetch_backend pattern only knows the built-in fetchers, accept every installed one (plugins too)
    try:
        import re
        from changedetectionio import content_fetchers
        fetcher_names = sorted(name for name, _description in content_fetchers.available_fetchers())
        if fetcher_names:
            spec_dict['components']['schemas']['WatchBase']['properties']['fetch_backend']['pattern'] = \
                '^(system|extra_browser_.+|' + '|'.join(re.escape(n) for n in fetcher_names) + ')$'
    except Exception as e:
        logger.warning(f"Failed to add installed fetchers to the API spec: {e}")

    try:
        from changedetectionio.processors import find_processors, get_parent_module
        # The static spec only lists the built-ins, accept every installed processor (plugins too)
        processor_names = sorted({proc_name for _module, proc_name in find_processors()})
        if processor_names:
            spec_dict['components']['schemas']['WatchBase']['properties']['processor']['enum'] = processor_names
        for module, proc_name in find_processors():
            parent = get_parent_module(module)
            if not parent or not hasattr(parent, '__file__'):
                continue
            api_yaml_path = os.path.join(os.path.dirname(parent.__file__), 'api.yaml')
            if not os.path.exists(api_yaml_path):
                continue
            with open(api_yaml_path, 'r', encoding='utf-8') as f:
                proc_spec = yaml.safe_load(f)
            # Merge schemas
            proc_schemas = proc_spec.get('components', {}).get('schemas', {})
            spec_dict['components']['schemas'].update(proc_schemas)
            # Inject processor_config_{name} into WatchBase if the schema is defined
            schema_key = f'processor_config_{proc_name}'
            if schema_key in proc_schemas:
                spec_dict['components']['schemas']['WatchBase']['properties'][schema_key] = {
                    '$ref': f'#/components/schemas/{schema_key}'
                }
            # Inject processor_state_{name} into the Watch (response) schema, read-only, see get_processor_api_fields()
            state_key = f'processor_state_{proc_name}'
            if state_key in proc_schemas:
                watch_schema = spec_dict['components']['schemas']['Watch']
                watch_props = next(s for s in watch_schema['allOf'] if 'properties' in s)['properties']
                watch_props[state_key] = {
                    'allOf': [{'$ref': f'#/components/schemas/{state_key}'}],
                    'readOnly': True,
                }
            # Append x-code-samples from processor paths into existing path operations
            for path, path_item in proc_spec.get('paths', {}).items():
                if path not in spec_dict.get('paths', {}):
                    continue
                for method, operation in path_item.items():
                    if method not in spec_dict['paths'][path]:
                        continue
                    if 'x-code-samples' in operation:
                        existing = spec_dict['paths'][path][method].get('x-code-samples', [])
                        spec_dict['paths'][path][method]['x-code-samples'] = existing + operation['x-code-samples']
    except Exception as e:
        logger.warning(f"Failed to merge processor API specs: {e}")

    return spec_dict


@functools.cache
def get_openapi_spec():
    """Lazy load OpenAPI spec and dependencies only when validation is needed."""
    from openapi_core import OpenAPI  # Lazy import - saves ~10.7 MB on startup
    # The API key is checked by auth.check_token, which also knows when the key is switched off in the settings.
    # Left in, a request without the key fails here first and its parameters and body are never looked at.
    spec_dict = dict(build_merged_spec_dict())
    spec_dict.pop('security', None)
    return OpenAPI.from_dict(spec_dict)

@functools.cache
def get_openapi_request_class():
    """The request handed to the spec validator, with the app's own path (lazy, like get_openapi_spec())."""
    from openapi_core.contrib.flask import FlaskOpenAPIRequest

    class AppPathOpenAPIRequest(FlaskOpenAPIRequest):
        # The spec describes the app's own paths. Served under a sub-path (X-Forwarded-Prefix) the
        # library puts that prefix in front, no server in the spec matches, and nothing is validated.
        def get_path(self, path):
            return path

    return AppPathOpenAPIRequest

@functools.cache
def get_openapi_schema_dict():
    """
    Get the raw OpenAPI spec dictionary for schema access.

    Used by Import endpoint to validate and convert query parameters.
    Returns the merged YAML dict (not the OpenAPI object).
    """
    return build_merged_spec_dict()

@functools.cache
def _resolve_schema_properties(schema_name):
    """
    Generic helper to resolve schema properties, including allOf inheritance.

    Args:
        schema_name: Name of the schema (e.g., 'WatchBase', 'Watch', 'Tag')

    Returns:
        dict: All properties including inherited ones from $ref schemas
    """
    spec_dict = get_openapi_schema_dict()
    schema = spec_dict['components']['schemas'].get(schema_name, {})

    properties = {}

    # Handle allOf (schema inheritance)
    if 'allOf' in schema:
        for item in schema['allOf']:
            # Resolve $ref to parent schema
            if '$ref' in item:
                ref_path = item['$ref'].split('/')[-1]
                ref_schema = spec_dict['components']['schemas'].get(ref_path, {})
                properties.update(ref_schema.get('properties', {}))
            # Add schema-specific properties
            if 'properties' in item:
                properties.update(item['properties'])
    else:
        # Direct properties (no inheritance)
        properties = schema.get('properties', {})

    return properties


@functools.cache
def get_watch_schema_properties():
    """
    Extract watch schema properties from OpenAPI spec for Import endpoint.

    Returns WatchBase properties (all writable Watch fields).
    """
    return _resolve_schema_properties('WatchBase')

# Import readonly field utilities from shared module (avoids circular dependencies with model layer)
from changedetectionio.model.schema_utils import get_readonly_watch_fields, get_readonly_tag_fields  # noqa: F401

@functools.cache
def get_tag_schema_properties():
    """
    Extract Tag schema properties from OpenAPI spec.

    Returns WatchBase properties + Tag-specific properties (overrides_watch).
    """
    return _resolve_schema_properties('Tag')

def strip_private_keys(data):
    """
    Remove `__`-prefixed keys from a watch/tag dict at the API boundary.

    These are transient in-memory fields (e.g. `__check_status` set by the worker to
    surface "Fetching...." in the UI) and are not part of the public OpenAPI
    contract. They must never appear in GET responses (otherwise a client that
    round-trips GET → PUT trips the unknown-field validator), and must be silently
    discarded from incoming PUT/POST payloads.

    Returns a new dict; the input is not mutated.
    """
    if not isinstance(data, dict):
        return data
    return {k: v for k, v in data.items() if not (isinstance(k, str) and k.startswith('__'))}


def strip_internal_api_fields(data):
    """
    Strip both `__`-prefixed keys AND system-managed fields that aren't in the public
    OpenAPI spec (skip-cache hashes, LLM runtime state, processor-set status, etc.).

    Use this at every public API boundary so GET responses and PUT/POST payloads agree
    on what's part of the contract. The set of system-managed fields lives in
    model/schema_utils.py:SYSTEM_MANAGED_NON_SPEC_FIELDS — extend it there, not here.

    Returns a new dict; the input is not mutated.
    """
    if not isinstance(data, dict):
        return data
    from changedetectionio.model.schema_utils import SYSTEM_MANAGED_NON_SPEC_FIELDS
    return {
        k: v for k, v in data.items()
        if not (isinstance(k, str) and (k.startswith('__') or k in SYSTEM_MANAGED_NON_SPEC_FIELDS))
    }


def get_processor_api_fields(watch, datastore, context):
    """
    Read-only processor fields for a watch in an API response, keyed by the watch's processor name.

    - processor_config_{name} + processor_config_{name}_source: the resolved config (tag override
      wins), only for context='get' since it reads from disk, and only when the processor documents
      that schema in its api.yaml.
    - processor_state_{name}: whatever the processor returns from the get_api_watch_processor_state
      hook, for both context='get' and context='list'. Core picks the key, the plugin never does.

    Args:
        watch: Watch model instance
        datastore: The application datastore
        context: 'get' (single watch) or 'list' (called once per watch in the listing)

    Returns:
        dict: Fields to merge into the response
    """
    processor_name = watch.get('processor') or 'text_json_diff'
    fields = {}

    if context == 'get':
        config_key = f'processor_config_{processor_name}'
        if config_key in get_openapi_schema_dict()['components']['schemas']:
            from changedetectionio.processors import get_resolved_processor_config
            config, source = get_resolved_processor_config(datastore, watch)
            fields[config_key] = config
            fields[f'{config_key}_source'] = source

    from changedetectionio.pluggy_interface import plugin_manager
    state = plugin_manager.hook.get_api_watch_processor_state(watch=watch, processor_name=processor_name, context=context)
    if state is not None:
        fields[f'processor_state_{processor_name}'] = state

    return fields


def strip_readonly_processor_fields(data):
    """
    Drop the read-only processor fields that get_processor_api_fields() adds to GET responses,
    so a client that round-trips GET -> PUT doesn't write them back (processor_config_{name}_source
    would otherwise be saved into the config file as if it were a setting).

    Returns a new dict; the input is not mutated.
    """
    return {
        k: v for k, v in data.items()
        if not (isinstance(k, str) and (k.startswith('processor_state_') or
                                        (k.startswith('processor_config_') and k.endswith('_source'))))
    }


def validate_openapi_request(operation_id, validate_get=False):
    """Decorator to validate incoming requests against OpenAPI spec.

    GET requests are skipped unless validate_get is set: they have no body, and the query
    parameters of most GET operations are read more loosely by the view than the spec describes.
    Set validate_get on an operation whose spec lists exactly what its query parameters accept,
    a value outside of that is then a 400 that names the parameter.
    """
    def decorator(f):
        @functools.wraps(f)
        def wrapper(*args, **kwargs):
            from werkzeug.exceptions import BadRequest
            try:
                if validate_get or request.method.upper() != 'GET':
                    # Lazy import - only loaded when actually validating a request
                    from openapi_core.templating.paths.exceptions import PathError
                    from openapi_core.validation.request.exceptions import ParameterValidationError

                    spec = get_openapi_spec()
                    openapi_request = get_openapi_request_class()(request)
                    result = spec.unmarshal_request(openapi_request)
                    if result.errors:
                        error_details = []
                        for error in result.errors:
                            # Skip path/server validation errors for reverse proxy compatibility
                            # Flask routing already validates that endpoints exist (returns 404 if not).
                            # OpenAPI validation here is primarily for request body schema validation.
                            # When behind nginx/reverse proxy, URLs may have path prefixes that don't
                            # match the OpenAPI server definitions, causing false positives.
                            if isinstance(error, PathError):
                                logger.debug(f"API Call - Skipping path/server validation (delegated to Flask): {error}")
                                continue

                            error_str = str(error)
                            # Extract detailed schema errors from __cause__
                            if hasattr(error, '__cause__') and hasattr(error.__cause__, 'schema_errors'):
                                for schema_error in error.__cause__.schema_errors:
                                    if isinstance(error, ParameterValidationError):
                                        field = error.name
                                    else:
                                        field = '.'.join(str(p) for p in schema_error.path) if schema_error.path else 'body'
                                    msg = schema_error.message if hasattr(schema_error, 'message') else str(schema_error)
                                    error_details.append(f"{field}: {msg}")
                            else:
                                error_details.append(error_str)

                        # Only raise if we have actual validation errors (not path/server issues)
                        if error_details:
                            logger.error(f"API Call - Validation failed: {'; '.join(error_details)}")
                            raise BadRequest(f"Validation failed: {'; '.join(error_details)}")
            except BadRequest:
                # Re-raise BadRequest exceptions (validation failures)
                raise
            except Exception as e:
                # If OpenAPI spec loading fails, log but don't break existing functionality
                logger.critical(f"OpenAPI validation warning for {operation_id}: {e}")
                abort(500)
            return f(*args, **kwargs)
        return wrapper
    return decorator

# Import all API resources
from .Watch import Watch, WatchHistory, WatchSingleHistory, WatchHistoryDiff, CreateWatch, WatchFavicon  # noqa: F401
from .Tags import Tags, Tag  # noqa: F401
from .Import import Import  # noqa: F401
from .SystemInfo import SystemInfo  # noqa: F401
from .Spec import Spec  # noqa: F401
from .Notifications import Notifications  # noqa: F401

