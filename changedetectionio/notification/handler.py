
import time
import re
from loguru import logger
from urllib.parse import urlparse
from .email_helpers import as_monospaced_html_email
from .masking import notification_url_for_logs, strip_notification_secrets
from ..restricted_address_guard import RestrictedAddressScope, refuse_restricted_addresses
from ..validate_url import notification_private_destinations_allowed
from ..diff import HTML_REMOVED_STYLE, REMOVED_PLACEMARKER_OPEN, REMOVED_PLACEMARKER_CLOSED, ADDED_PLACEMARKER_OPEN, HTML_ADDED_STYLE, \
    ADDED_PLACEMARKER_CLOSED, CHANGED_INTO_PLACEMARKER_OPEN, CHANGED_INTO_PLACEMARKER_CLOSED, CHANGED_PLACEMARKER_OPEN, \
    CHANGED_PLACEMARKER_CLOSED, HTML_CHANGED_STYLE, HTML_CHANGED_INTO_STYLE
import re

from ..notification_service import NotificationContextData, add_rendered_diff_to_notification_vars

newline_re = re.compile(r'\r\n|\r|\n')

def markup_text_links_to_html(body):
    """
    Convert plaintext to HTML with clickable links.
    Uses Jinja2's escape and Markup for XSS safety.
    """
    from linkify_it import LinkifyIt
    from markupsafe import Markup, escape

    # Links without http:// too, linkify-it-py 3 does not look for them by default
    linkify = LinkifyIt(options={'fuzzy_link': True})

    # Match URLs in the ORIGINAL text (before escaping)
    matches = linkify.match(body)

    if not matches:
        # No URLs, just escape everything
        return Markup(escape(body))

    result = []
    last_index = 0

    # Process each URL match
    for match in matches:
        # Add escaped text before the URL
        if match.index > last_index:
            text_part = body[last_index:match.index]
            result.append(escape(text_part))

        # Add the link with escaped URL (both in href and display)
        url = match.url
        result.append(Markup(f'<a href="{escape(url)}">{escape(url)}</a>'))

        last_index = match.last_index

    # Add remaining escaped text
    if last_index < len(body):
        result.append(escape(body[last_index:]))

    # Join all parts
    return str(Markup(''.join(str(part) for part in result)))

def notification_format_align_with_apprise(n_format : str):
    """
    Correctly align changedetection's formats with apprise's formats
    Probably these are the same - but good to be sure.
    These set the expected OUTPUT format type
    :param n_format:
    :return:
    """
    from apprise import NotifyFormat

    if not n_format:
        return NotifyFormat.TEXT.value

    if n_format.startswith('html'):
        # Apprise only knows 'html' not 'htmlcolor' etc, which shouldnt matter here
        n_format = NotifyFormat.HTML.value
    elif n_format.startswith('markdown'):
        # probably the same but just to be safe
        n_format = NotifyFormat.MARKDOWN.value
    elif n_format.startswith('text'):
        # probably the same but just to be safe
        n_format = NotifyFormat.TEXT.value
    else:
        n_format = NotifyFormat.TEXT.value

    return n_format


def apply_html_color_to_body(n_body: str):
    # https://github.com/dgtlmoon/changedetection.io/issues/821#issuecomment-1241837050
    n_body = n_body.replace(REMOVED_PLACEMARKER_OPEN,
                            f'<span style="{HTML_REMOVED_STYLE}" role="deletion" aria-label="Removed text" title="Removed text">')
    n_body = n_body.replace(REMOVED_PLACEMARKER_CLOSED, f'</span>')
    n_body = n_body.replace(ADDED_PLACEMARKER_OPEN,
                            f'<span style="{HTML_ADDED_STYLE}" role="insertion" aria-label="Added text" title="Added text">')
    n_body = n_body.replace(ADDED_PLACEMARKER_CLOSED, f'</span>')
    # Handle changed/replaced lines (old → new)
    n_body = n_body.replace(CHANGED_PLACEMARKER_OPEN,
                            f'<span style="{HTML_CHANGED_STYLE}" role="note" aria-label="Changed text" title="Changed text">')
    n_body = n_body.replace(CHANGED_PLACEMARKER_CLOSED, f'</span>')
    n_body = n_body.replace(CHANGED_INTO_PLACEMARKER_OPEN,
                            f'<span style="{HTML_CHANGED_INTO_STYLE}" role="note" aria-label="Changed into" title="Changed into">')
    n_body = n_body.replace(CHANGED_INTO_PLACEMARKER_CLOSED, f'</span>')
    return n_body

def apply_discord_markdown_to_body(n_body):
    """
    Discord does not support <del> but it supports non-standard ~~strikethrough~~
    :param n_body:
    :return:
    """
    import re
    # Define the mapping between your placeholders and markdown markers
    replacements = [
        (REMOVED_PLACEMARKER_OPEN, '~~', REMOVED_PLACEMARKER_CLOSED, '~~'),
        (ADDED_PLACEMARKER_OPEN, '**', ADDED_PLACEMARKER_CLOSED, '**'),
        (CHANGED_PLACEMARKER_OPEN, '~~', CHANGED_PLACEMARKER_CLOSED, '~~'),
        (CHANGED_INTO_PLACEMARKER_OPEN, '**', CHANGED_INTO_PLACEMARKER_CLOSED, '**'),
    ]
    # So that the markdown gets added without any whitespace following it which would break it
    for open_tag, open_md, close_tag, close_md in replacements:
        # Regex: match opening tag, optional whitespace, capture the content, optional whitespace, then closing tag
        pattern = re.compile(
            re.escape(open_tag) + r'(\s*)(.*?)?(\s*)' + re.escape(close_tag),
            flags=re.DOTALL
        )
        n_body = pattern.sub(lambda m: f"{m.group(1)}{open_md}{m.group(2)}{close_md}{m.group(3)}", n_body)
    return n_body

def apply_standard_markdown_to_body(n_body):
    """
    Apprise does not support ~~strikethrough~~ but it will convert <del> to HTML strikethrough.
    :param n_body:
    :return:
    """
    import re
    # Define the mapping between your placeholders and markdown markers
    replacements = [
        (REMOVED_PLACEMARKER_OPEN, '<del>', REMOVED_PLACEMARKER_CLOSED, '</del>'),
        (ADDED_PLACEMARKER_OPEN, '**', ADDED_PLACEMARKER_CLOSED, '**'),
        (CHANGED_PLACEMARKER_OPEN, '<del>', CHANGED_PLACEMARKER_CLOSED, '</del>'),
        (CHANGED_INTO_PLACEMARKER_OPEN, '**', CHANGED_INTO_PLACEMARKER_CLOSED, '**'),
    ]

    # So that the markdown gets added without any whitespace following it which would break it
    for open_tag, open_md, close_tag, close_md in replacements:
        # Regex: match opening tag, optional whitespace, capture the content, optional whitespace, then closing tag
        pattern = re.compile(
            re.escape(open_tag) + r'(\s*)(.*?)?(\s*)' + re.escape(close_tag),
            flags=re.DOTALL
        )
        n_body = pattern.sub(lambda m: f"{m.group(1)}{open_md}{m.group(2)}{close_md}{m.group(3)}", n_body)
    return n_body


# Red / yellow / green circles: Unicode, so they show the same in Slack's apps, e-mail digests and exports
SLACK_REMOVED_MARK = '\U0001F534'
SLACK_CHANGED_MARK = '\U0001F7E1'
SLACK_ADDED_MARK = '\U0001F7E2'


def is_slack_url(url):
    """slack:// and anything addressed to a Slack webhook (https://, or our post:// posts:// handlers)."""
    url = (url or '').strip().lower()
    return url.startswith('slack://') or '://hooks.slack.com/' in url or '://hooks.slack-gov.com/' in url


def replace_placemarkers_in_text(text, url, requested_output_format):
    """
    Replace diff placemarkers in text based on the URL service type and requested output format.
    Used for both notification title and body to ensure consistent placeholder replacement.

    :param text: The text to process
    :param url: The notification URL (to detect service type)
    :param requested_output_format: The output format (html, htmlcolor, markdown, text, etc.)
    :return: Processed text with placemarkers replaced
    """
    if not text:
        return text

    if url.startswith('tgram://'):
        # Telegram only supports a limited subset of HTML
        # Use strikethrough for removed content, bold for added content
        text = text.replace(REMOVED_PLACEMARKER_OPEN, '<s>')
        text = text.replace(REMOVED_PLACEMARKER_CLOSED, '</s>')
        text = text.replace(ADDED_PLACEMARKER_OPEN, '<b>')
        text = text.replace(ADDED_PLACEMARKER_CLOSED, '</b>')
        # Handle changed/replaced lines (old → new)
        text = text.replace(CHANGED_PLACEMARKER_OPEN, '<s>')
        text = text.replace(CHANGED_PLACEMARKER_CLOSED, '</s>')
        text = text.replace(CHANGED_INTO_PLACEMARKER_OPEN, '<b>')
        text = text.replace(CHANGED_INTO_PLACEMARKER_CLOSED, '</b>')
    elif (url.startswith('discord://') or url.startswith('https://discordapp.com/api/webhooks')
          or url.startswith('https://discord.com/api')) and requested_output_format == 'html':
        # Discord doesn't support HTML, use Discord markdown
        text = apply_discord_markdown_to_body(n_body=text)
    elif is_slack_url(url):
        # Slack renders neither HTML nor colours (the "HTML Color" spans would simply be stripped and
        # the reader could no longer tell what was removed from what was added), so mark each line
        # with a coloured emoji and a word. Same for every format, also for a JSON body posted
        # straight to a Slack webhook, where HTML attributes would break the JSON.
        text = text.replace(REMOVED_PLACEMARKER_OPEN, f'{SLACK_REMOVED_MARK} (removed) ')
        text = text.replace(REMOVED_PLACEMARKER_CLOSED, '')
        text = text.replace(ADDED_PLACEMARKER_OPEN, f'{SLACK_ADDED_MARK} (added) ')
        text = text.replace(ADDED_PLACEMARKER_CLOSED, '')
        text = text.replace(CHANGED_PLACEMARKER_OPEN, f'{SLACK_CHANGED_MARK} (changed) ')
        text = text.replace(CHANGED_PLACEMARKER_CLOSED, '')
        text = text.replace(CHANGED_INTO_PLACEMARKER_OPEN, f'{SLACK_ADDED_MARK} (into) ')
        text = text.replace(CHANGED_INTO_PLACEMARKER_CLOSED, '')
    elif url.startswith('pover://') and requested_output_format == 'htmlcolor':
        # Apprise preserves font colors for Pushover but strips CSS spans.
        text = text.replace(REMOVED_PLACEMARKER_OPEN, '<font color="#b30000">')
        text = text.replace(REMOVED_PLACEMARKER_CLOSED, '</font>')
        text = text.replace(ADDED_PLACEMARKER_OPEN, '<font color="#406619">')
        text = text.replace(ADDED_PLACEMARKER_CLOSED, '</font>')
        text = text.replace(CHANGED_PLACEMARKER_OPEN, '<font color="#b30000">')
        text = text.replace(CHANGED_PLACEMARKER_CLOSED, '</font>')
        text = text.replace(CHANGED_INTO_PLACEMARKER_OPEN, '<font color="#406619">')
        text = text.replace(CHANGED_INTO_PLACEMARKER_CLOSED, '</font>')
    elif requested_output_format == 'htmlcolor':
        # https://github.com/dgtlmoon/changedetection.io/issues/821#issuecomment-1241837050
        text = text.replace(REMOVED_PLACEMARKER_OPEN, f'<span style="{HTML_REMOVED_STYLE}" role="deletion" aria-label="Removed text" title="Removed text">')
        text = text.replace(REMOVED_PLACEMARKER_CLOSED, f'</span>')
        text = text.replace(ADDED_PLACEMARKER_OPEN, f'<span style="{HTML_ADDED_STYLE}" role="insertion" aria-label="Added text" title="Added text">')
        text = text.replace(ADDED_PLACEMARKER_CLOSED, f'</span>')
        # Handle changed/replaced lines (old → new)
        text = text.replace(CHANGED_PLACEMARKER_OPEN, f'<span style="{HTML_CHANGED_STYLE}" role="note" aria-label="Changed text" title="Changed text">')
        text = text.replace(CHANGED_PLACEMARKER_CLOSED, f'</span>')
        text = text.replace(CHANGED_INTO_PLACEMARKER_OPEN, f'<span style="{HTML_CHANGED_INTO_STYLE}" role="note" aria-label="Changed into" title="Changed into">')
        text = text.replace(CHANGED_INTO_PLACEMARKER_CLOSED, f'</span>')
    elif requested_output_format == 'markdown':
        # Markdown to HTML - Apprise will convert this to HTML
        text = apply_standard_markdown_to_body(n_body=text)
    else:
        # plaintext, html, and default - use simple text markers
        text = text.replace(REMOVED_PLACEMARKER_OPEN, '(removed) ')
        text = text.replace(REMOVED_PLACEMARKER_CLOSED, '')
        text = text.replace(ADDED_PLACEMARKER_OPEN, '(added) ')
        text = text.replace(ADDED_PLACEMARKER_CLOSED, '')
        text = text.replace(CHANGED_PLACEMARKER_OPEN, f'(changed) ')
        text = text.replace(CHANGED_PLACEMARKER_CLOSED, f'')
        text = text.replace(CHANGED_INTO_PLACEMARKER_OPEN, f'(into) ')
        text = text.replace(CHANGED_INTO_PLACEMARKER_CLOSED, f'')

    return text

def apply_service_tweaks(url, n_body, n_title, requested_output_format):

    from .apprise_plugin.assets import APPRISE_AVATAR_URL
    logger.debug(f"Applying markup in '{requested_output_format}' mode")

    # Re 323 - Limit discord length to their 2000 char limit total or it wont send.
    # Because different notifications may require different pre-processing, run each sequentially :(
    # 2000 bytes minus -
    #     200 bytes for the overhead of the _entire_ json payload, 200 bytes for {tts, wait, content} etc headers
    #     Length of URL - Incase they specify a longer custom avatar_url

    if not n_body or not n_body.strip():
        return url, n_body, n_title

    # Normalize URL scheme to lowercase to prevent case-sensitivity issues
    # e.g., "Discord://webhook" -> "discord://webhook", "TGRAM://bot123" -> "tgram://bot123"
    scheme_separator_pos = url.find('://')
    if scheme_separator_pos > 0:
        url = url[:scheme_separator_pos].lower() + url[scheme_separator_pos:]

    # So if no avatar_url is specified, add one so it can be correctly calculated into the total payload
    parsed = urlparse(url)
    k = '?' if not parsed.query else '&'
    if url and not 'avatar_url' in url \
            and not url.startswith('mail') \
            and not url.startswith('post') \
            and not url.startswith('get') \
            and not url.startswith('delete') \
            and not url.startswith('put'):
        url += k + f"avatar_url={APPRISE_AVATAR_URL}"

    # Replace placemarkers in title first (this was the missing piece causing the bug)
    # Titles are ALWAYS plain text across all notification services (Discord embeds, Slack attachments,
    # email Subject headers, etc.), so we always use 'text' format for title placemarker replacement
    # Looking over apprise library it seems that all plugins only expect plain-text.
    n_title = replace_placemarkers_in_text(n_title, url, 'text')

    if url.startswith('tgram://'):
        # Telegram only supports a limit subset of HTML, remove the '<br>' we place in.
        # re https://github.com/dgtlmoon/changedetection.io/issues/555
        # @todo re-use an existing library we have already imported to strip all non-allowed tags
        n_body = n_body.replace('<br>', '\n')
        n_body = n_body.replace('</br>', '\n')
        n_body = newline_re.sub('\n', n_body)

        # Replace placemarkers for body
        n_body = replace_placemarkers_in_text(n_body, url, requested_output_format)

        # real limit is 4096, but minus some for extra metadata
        payload_max_size = 3600
        body_limit = max(0, payload_max_size - len(n_title))
        n_title = n_title[0:payload_max_size]
        n_body = n_body[0:body_limit]

    elif (url.startswith('discord://') or url.startswith('https://discordapp.com/api/webhooks')
          or url.startswith('https://discord.com/api'))\
            and 'html' in requested_output_format:
        # Discord doesn't render HTML — convert markup to plain text equivalents.
        # &nbsp; is injected upstream to preserve double-spaces for HTML email clients;
        # Discord displays it as the literal string "&nbsp;" so strip it here.
        n_body = n_body.strip().replace('<br>', '\n')
        n_body = n_body.replace('</br>', '\n')
        n_body = n_body.replace('&nbsp;', ' ')
        n_body = newline_re.sub('\n', n_body)

        # Don't replace placeholders or truncate here - let the custom Discord plugin handle it
        # The plugin will use embeds (6000 char limit across all embeds) if placeholders are present,
        # or plain content (2000 char limit) otherwise

        # Only do placeholder replacement if NOT using htmlcolor (which triggers embeds in custom plugin)
        if requested_output_format == 'html':
            # No diff placeholders, use Discord markdown for any other formatting
            # Use Discord markdown: strikethrough for removed, bold for added
            n_body = replace_placemarkers_in_text(n_body, url, requested_output_format)

            # Apply 2000 char limit for plain content
            payload_max_size = 1700
            body_limit = max(0, payload_max_size - len(n_title))
            n_title = n_title[0:payload_max_size]
            n_body = n_body[0:body_limit]
        # else: our custom Discord plugin will convert any placeholders left over into embeds with color bars

    # Is not discord/tgram and they want htmlcolor
    elif requested_output_format == 'htmlcolor':
        n_body = replace_placemarkers_in_text(n_body, url, requested_output_format)
        n_body = newline_re.sub('<br>\n', n_body)
    elif requested_output_format == 'html':
        n_body = replace_placemarkers_in_text(n_body, url, requested_output_format)
        n_body = newline_re.sub('<br>\n', n_body)
    elif requested_output_format == 'markdown':
        # Markdown to HTML - Apprise will convert this to HTML
        n_body = replace_placemarkers_in_text(n_body, url, requested_output_format)

    else: #plaintext etc default
        n_body = replace_placemarkers_in_text(n_body, url, requested_output_format)

    return url, n_body, n_title


def sender_takes_diff_markers(url, requested_output_format):
    """True for the one case where a body goes to its sender with the diff's markers still in it, on purpose:
    the Discord sender (apprise_plugin/discord.py) makes its coloured blocks from them in the "HTML Color" style,
    see apply_service_tweaks()."""
    url = (url or '').lower()
    return requested_output_format == 'htmlcolor' and (
        url.startswith('discord://') or url.startswith('https://discordapp.com/api/webhooks') or url.startswith('https://discord.com/api'))


def diff_markers_as_words(text):
    """The diff's internal markers as the words the plain text style uses ("(removed) ...", "(into) ..."), for
    showing a body that still has them: the Discord sender is given the markers and makes its coloured blocks
    from them itself."""
    for marker, word in ((REMOVED_PLACEMARKER_OPEN, '(removed) '), (ADDED_PLACEMARKER_OPEN, '(added) '),
                         (CHANGED_PLACEMARKER_OPEN, '(changed) '), (CHANGED_INTO_PLACEMARKER_OPEN, '(into) '),
                         (REMOVED_PLACEMARKER_CLOSED, ''), (ADDED_PLACEMARKER_CLOSED, ''),
                         (CHANGED_PLACEMARKER_CLOSED, ''), (CHANGED_INTO_PLACEMARKER_CLOSED, '')):
        text = text.replace(marker, word)
    return text


def apply_system_notification_defaults(n_object, datastore):
    """A notification without its own title, body or format takes the system's."""
    app_settings = datastore.data['settings']['application']
    for key in ('notification_body', 'notification_title', 'notification_format'):
        if not n_object.get(key) and app_settings.get(key):
            n_object[key] = app_settings.get(key)


def render_notification_tokens(n_object: NotificationContextData, datastore):
    """What each notification URL of this notification is given, finished: one
    {'url', 'title', 'body', 'apprise_input_format', 'url_output_format'} per URL, with every token filled in and
    everything done that a send does to them (the diff's colours as the service's kind of markup, links, the
    format). For a notification that waits (the notification queue): stored with 'tokens_rendered' set,
    process_notification() sends exactly that and prepares nothing a second time. So what is looked at, edited and
    retried later is what goes out, not a template that would come out differently by then."""
    return process_notification(n_object, datastore, render_only=True) or []


def process_notification(n_object: NotificationContextData, datastore, render_only=False):
    import apprise
    from apprise import NotifyFormat
    from .apprise_plugin.assets import apprise_asset
    from changedetectionio.jinja2_custom import render as jinja_render
    from . import USE_SYSTEM_DEFAULT_NOTIFICATION_FORMAT_FOR_WATCH, default_notification_format
    # be sure its registered
    from .apprise_plugin.custom_handlers import apprise_http_custom_handler  # noqa: F401
    # Register custom Discord plugin
    from .apprise_plugin.discord import NotifyDiscordCustom

    if not isinstance(n_object, NotificationContextData):
        raise TypeError(f"Expected NotificationContextData, got {type(n_object)}")

    now = time.time()
    if n_object.get('notification_timestamp'):
        logger.trace(f"Time since queued {now-n_object['notification_timestamp']:.3f}s")

    # Insert variables into the notification content
    notification_parameters = create_notification_parameters(n_object, datastore)

    requested_output_format = n_object.get('notification_format', default_notification_format)
    logger.debug(f"Requested notification output format: '{requested_output_format}'")

    # If we arrived with 'System default' then look it up
    if requested_output_format == USE_SYSTEM_DEFAULT_NOTIFICATION_FORMAT_FOR_WATCH:
        # Initially text or whatever
        requested_output_format = datastore.data['settings']['application'].get('notification_format', default_notification_format)

    requested_output_format_original = requested_output_format

    # Now clean it up so it fits perfectly with apprise
    requested_output_format = notification_format_align_with_apprise(n_format=requested_output_format)

    logger.trace(f"Complete notification body including Jinja and placeholders calculated in  {time.time() - now:.2f}s")

    # https://github.com/caronc/apprise/wiki/Development_LogCapture
    # Anything higher than or equal to WARNING (which covers things like Connection errors)
    # raise it as an exception

    sent_objs = []

    if 'as_async' in n_object:
        apprise_asset.async_mode = n_object.get('as_async')

    # Override Apprise's built-in Discord plugin with our custom one
    # This allows us to use colored embeds for diff content
    # First remove the built-in discord plugin, then add our custom one
    apprise.plugins.N_MGR.remove('discord')
    apprise.plugins.N_MGR.add(NotifyDiscordCustom, schemas='discord')

    if not n_object.get('notification_urls'):
        return None

    word_diff = requested_output_format_original != 'text'
    watch = datastore.data['watching'].get(n_object['uuid'])
    processor_name = watch.processor_in_use if watch else None
    if processor_name:
        from changedetectionio.processors import get_processor_module
        processor_module = get_processor_module(processor_name)
        processor_class = getattr(processor_module, 'perform_site_check', None)
        preferred_diff_mode = getattr(processor_class, 'preferred_diff_mode', None)
        if preferred_diff_mode in ('line', 'word'):
            word_diff = preferred_diff_mode == 'word'

    # 'body_is_html': whoever asked for this render shows the body as HTML whatever the format is called, an RSS
    # item's description is ('text' is that text in a <pre>), so what the page and the watch hold is escaped for it
    body_is_html = bool(n_object.get('body_is_html'))
    # 'markdown' is made into HTML before it is sent (prepare_for_url), and HTML in markdown stays HTML: what the
    # page holds was sent on as live markup in that format (GHSA-pxcj-3pmf-g5v9)
    escape_page_content = ('html' in requested_output_format or body_is_html
                           or requested_output_format == NotifyFormat.MARKDOWN.value)

    n_object.update(add_rendered_diff_to_notification_vars(
        notification_scan_text=n_object.get('notification_body', '')+n_object.get('notification_title', ''),
        current_snapshot=n_object.get('current_snapshot'),
        prev_snapshot=n_object.get('prev_snapshot'),
        word_diff=word_diff,
        # HTML-format notifications must escape diff content (GHSA-q8xq-qg4x-wphg).
        # FormattableDiff/Extract escape internally so {{ diff(...) }} stays callable —
        # the post-Jinja escape loop below would otherwise convert them to plain str.
        escape_output=escape_page_content,
        )
    )

    # {{ raw_diff }} always holds the actual diff regardless of AI Change Summary
    n_object['raw_diff'] = n_object.get('diff', '')

    # AI Change Summary: optionally replace {{ diff }} with the AI summary
    _llm_change_summary = (n_object.get('_llm_change_summary') or '').strip()
    from changedetectionio.llm.evaluator import get_llm_settings
    _override_diff = get_llm_settings(datastore).override_diff_with_summary
    if _llm_change_summary and _override_diff:
        n_object['diff'] = _llm_change_summary

    # Lazily populate llm_summary / llm_intent if used in notification template
    scan_text = n_object.get('notification_body', '') + n_object.get('notification_title', '')
    if 'llm_summary' in scan_text or 'llm_intent' in scan_text or 'raw_diff' in scan_text:
        n_object['llm_summary'] = _llm_change_summary or (n_object.get('_llm_result') or {}).get('summary', '')
        n_object['llm_intent'] = n_object.get('_llm_intent', '')

    # Escape diff/snapshot variables before Jinja renders them into an HTML notification.
    # GHSA-q8xq-qg4x-wphg: inscriptis decodes HTML entities when converting text/html
    # pages to snapshot text, so a page that visibly displays "&lt;a href...&gt;" yields
    # literal "<a href...>" in the snapshot — which would otherwise render as live
    # markup in HTML emails / Telegram (parse_mode=html) / Discord embeds, letting a
    # watched page inject phishing links into the operator's notification channel.
    # Also covers #3529 — raw '<' chars from text/plain pages breaking HTML email layout.
    # The operator's own template HTML (e.g. <a href="{{watch_url}}">) is outside the
    # variable values so it stays untouched. Diff placemarkers contain no HTML chars,
    # so they survive escape and are still replaced with <span> tags later.
    title_parameters = notification_parameters
    if escape_page_content:
        from markupsafe import escape as html_escape
        from changedetectionio.notification_service import FormattableDiff, FormattableExtract
        _page_content_keys = {'raw_diff', 'current_snapshot', 'prev_snapshot', 'triggered_text'}
        if body_is_html:
            # Typed in by whoever may edit a watch, which is anybody when no password is set (GHSA-5j55-mrw9-6cw2)
            _page_content_keys |= {'watch_url', 'watch_open_url', 'watch_tag'}
        for key in [k for k in notification_parameters if k.startswith('diff') or k in _page_content_keys]:
            value = notification_parameters.get(key)
            if not value:
                continue
            # FormattableDiff / FormattableExtract are callable str subclasses — {{ diff(lines=5) }}
            # etc. relies on __call__. Wrapping them with str(html_escape(...)) here would lose
            # __call__ and break those tokens. They escape internally via escape_output=True
            # (set by add_rendered_diff_to_notification_vars above) for both __str__ and __call__.
            if isinstance(value, (FormattableDiff, FormattableExtract)):
                continue
            notification_parameters[key] = str(html_escape(str(value)))

        # The page's own <title> ({{watch_title}}, unless the watch was given a title by hand) and the AI summary
        # of the page's text are the page's words as well. Escaped in the body only: the title is the subject
        # line of an e-mail, which is text and would show "&amp;". Not when the whole body is escaped anyway
        # (markup_text_links_to_html_links), that would escape them twice.
        title_parameters = dict(notification_parameters)
        if not n_object.get('markup_text_links_to_html_links'):
            for key in ('watch_title', 'llm_summary'):
                value = notification_parameters.get(key)
                if value:
                    notification_parameters[key] = str(html_escape(str(value)))

    # Prepared when it was queued (render_notification_tokens()): what it holds is what is sent, nothing below is
    # done to it a second time - a page's text with "{{" in it, or what was typed into it by hand since, is not a
    # template, and markup that is in it already is not marked up again
    tokens_rendered = bool(n_object.get('tokens_rendered'))

    def prepare_for_url(url):
        """Everything that makes the title and body this one notification URL is given: the tokens, links,
        whitespace, what the service needs (the diff's colours as its kind of markup, its length limit) and the
        format. None for a line that is no URL (empty, commented out)."""
        n_body = jinja_render(template_str=n_object.get('notification_body', ''), **notification_parameters)
        n_title = jinja_render(template_str=n_object.get('notification_title', ''), **title_parameters)

        if n_object.get('markup_text_links_to_html_links'):
            n_body = markup_text_links_to_html(body=n_body)

        url = url.strip()
        if not url or url.startswith('#'):
            logger.debug("Skipping commented out or empty notification URL")
            return None

        url = jinja_render(template_str=url, **notification_parameters)
        # Never the URL itself, its password or token would be in the logs with it

        if 'html' in requested_output_format:
            # Since the n_body is always some kind of text from the 'diff' engine, attempt to preserve whitespaces that get sent to the HTML output
            # But only where its more than 1 consecutive whitespace, otherwise "and this" becomes "and&nbsp;this" etc which is too much.
            n_body = n_body.replace('  ', '&nbsp;&nbsp;')

        (url, n_body, n_title) = apply_service_tweaks(url=url, n_body=n_body, n_title=n_title, requested_output_format=requested_output_format_original)

        apprise_input_format = "NO-THANKS-WE-WILL-MANAGE-ALL-OF-THIS"
        # Per URL. Markdown-to-HTML (or an explicit ?format= on this URL) must
        # not change the format used for the next notification URL (#4619).
        url_output_format = requested_output_format

        if not 'format=' in url:
            parsed_url = urlparse(url)
            prefix_add_to_url = '?' if not parsed_url.query else '&'

            # THIS IS THE TRICK HOW TO DISABLE APPRISE DOING WEIRD AUTO-CONVERSION WITH BREAKING BR TAGS ETC
            if 'html' in url_output_format:
                url = f"{url}{prefix_add_to_url}format={NotifyFormat.HTML.value}"
                apprise_input_format = NotifyFormat.HTML.value
            elif 'text' in url_output_format:
                url = f"{url}{prefix_add_to_url}format={NotifyFormat.TEXT.value}"
                apprise_input_format = NotifyFormat.TEXT.value

            elif url_output_format == NotifyFormat.MARKDOWN.value:
                # Convert markdown to HTML ourselves since not all plugins do this
                from apprise.conversion import markdown_to_html
                # Make sure there are paragraph breaks around horizontal rules
                n_body = n_body.replace('---', '\n\n---\n\n')
                n_body = markdown_to_html(n_body)
                url = f"{url}{prefix_add_to_url}format={NotifyFormat.HTML.value}"
                url_output_format = NotifyFormat.HTML.value
                apprise_input_format = NotifyFormat.HTML.value  # Changed from MARKDOWN to HTML

        else:
            # ?format was IN the apprise URL, they are kind of on their own here, we will try our best
            if 'format=html' in url:
                n_body = newline_re.sub('<br>\r\n', n_body)
                # This will also prevent apprise from doing conversion
                apprise_input_format = NotifyFormat.HTML.value
                url_output_format = NotifyFormat.HTML.value
            elif 'format=text' in url:
                apprise_input_format = NotifyFormat.TEXT.value
                url_output_format = NotifyFormat.TEXT.value

        return url, n_title, n_body, apprise_input_format, url_output_format

    if render_only:
        prepared = []
        for url in n_object['notification_urls']:
            result = prepare_for_url(url)
            if result is not None:
                finished = dict(zip(('url', 'title', 'body', 'apprise_input_format', 'url_output_format'), result))
                finished['sender_takes_diff_markers'] = sender_takes_diff_markers(finished['url'], requested_output_format_original)
                prepared.append(finished)
        return prepared

    used_urls = []
    all_sent = True
    with (apprise.LogCapture(level=apprise.logging.DEBUG) as logs):
        for url in n_object['notification_urls']:

            if tokens_rendered:
                url = url.strip()
                if not url or url.startswith('#'):
                    continue
                n_body = n_object.get('notification_body', '')
                n_title = n_object.get('notification_title', '')
                apprise_input_format = n_object.get('apprise_input_format') or "NO-THANKS-WE-WILL-MANAGE-ALL-OF-THIS"
                url_output_format = n_object.get('url_output_format') or requested_output_format
                takes_markers = bool(n_object.get('sender_takes_diff_markers'))
            else:
                prepared = prepare_for_url(url)
                if prepared is None:
                    continue
                url, n_title, n_body, apprise_input_format, url_output_format = prepared
                takes_markers = sender_takes_diff_markers(url, requested_output_format_original)

            # The checks every notification has to pass, on exactly what this service is about to be given
            # (notification_delivery/check_filters/). One that fails raises NotificationHardFail: not sent, and
            # not retried.
            from changedetectionio.notification_delivery.check_filters import NotificationToCheck, run_check_filters
            run_check_filters(NotificationToCheck(url=url, title=n_title, body=n_body, sender_takes_diff_markers=takes_markers,
                                                  watch_uuid=n_object.get('uuid')), datastore)
            # Never the URL itself, its password or token would be in the logs with it
            logger.info(f">> Process Notification: AppRise start notifying '{notification_url_for_logs(url)}'")
            used_urls.append(url)

#@todo on null:// (only if its a 1 url with null) probably doesnt need to actually .add/setup/etc
            sent_objs.append({'title': n_title,
                              'body': n_body,
                              'url': url,
                              # So that we can do a null:// call and get back exactly what would have been sent
                              'original_context': n_object })

            # Since the output is always based on the plaintext of the 'diff' engine, wrap it nicely.
            # It should always be similar to the 'history' part of the UI.
            # Wrap a copy: sent_objs keeps the rendered body, and only this mail URL is wrapped (#4619).
            notify_body = n_body
            if url.startswith('mail') and 'html' in url_output_format:
                if not '<pre' in notify_body and not '<body' in notify_body: # No custom HTML-ish body was setup already
                    notify_body = as_monospaced_html_email(content=notify_body, title=n_title)

            if not url.startswith('null://'):
                # One Apprise instance per URL. A single notify() after the loop sent
                # only the last URL's body and format to every service (#4619).
                url_apobj = apprise.Apprise(debug=True, asset=apprise_asset)
                # add() already logs why it cannot load a URL (kept by LogCapture below),
                # calling notify() on the empty instance would only add a misleading
                # "There are no service(s) to notify" warning.
                if not url_apobj.add(url):
                    all_sent = False
                else:
                    # Whatever the service, and whatever it connects to on the way (a redirect, a hostname whose DNS
                    # changed since it was looked at): a private or reserved address is refused where the connection
                    # is made. The sender only logs that it could not connect, the scope knows why.
                    # ALLOW_NOTIFICATION_DESTINATION_IANA_PRIVATE=true allows them for notifications only.
                    with (RestrictedAddressScope() if notification_private_destinations_allowed()
                          else refuse_restricted_addresses()) as address_guard:
                        result = url_apobj.notify(
                            title=n_title,
                            body=notify_body,
                            # `body_format` Tell apprise what format the INPUT is in, specify a wrong/bad type and it will force skip conversion in apprise
                            # &format= in URL Tell apprise what format the OUTPUT should be in (it can convert between)
                            body_format=apprise_input_format,
                            # False is not an option for AppRise, must be type None
                            attach=n_object.get('screenshot', None)
                        )
                    if address_guard.refused:
                        # Waiting does not fix this one: not retried, kept as failed with what to change
                        from changedetectionio.notification_delivery import IANARestrictedHardFail
                        logger.warning(f"Notification to '{notification_url_for_logs(url)}' refused: "
                                       f"{', '.join(sorted({str(r.address) + ' is ' + r.why for r in address_guard.refused}))}")
                        raise IANARestrictedHardFail()
                    # Only true when the service took the message
                    if not result:
                        all_sent = False

        # Returns empty string if nothing found, multi-line string otherwise
        # Without the passwords and tokens of the notification URLs: the sender hides them where it names the URL,
        # not in the address it really posts to. This text ends in the application log, the error and the
        # attempt's "Full log".
        log_value = strip_notification_secrets(logs.getvalue(), used_urls)

        # Never decided by what is in the log: a sender can warn about something and still deliver, and the log has
        # the message itself in it (a page that says "ERROR"). Failing those sends them again and again (#4989).
        if not all_sent:
            log_value = log_value or "The notification was not sent, the service gave no reason"
            logger.critical(log_value)
            raise Exception(log_value)

        # What the sender said while it worked, kept with the attempt (the notification activity's "Full log")
        for sent in sent_objs:
            sent['sender_log'] = log_value

    # Return what was sent for better logging - after the for loop
    return sent_objs


# Notification title + body content parameters get created here.
# ( Where we prepare the tokens in the notification to be replaced with actual values )
def create_notification_parameters(n_object: NotificationContextData, datastore):
    if not isinstance(n_object, NotificationContextData):
        raise TypeError(f"Expected NotificationContextData, got {type(n_object)}")

    ext_base_url = datastore.data['settings']['application'].get('active_base_url').strip('/')+'/'

    watch = datastore.data['watching'].get(n_object['uuid'])
    if watch:
        watch_title = datastore.data['watching'][n_object['uuid']].label
        tag_list = []
        tags = datastore.get_all_tags_for_watch(n_object['uuid'])
        if tags:
            for tag_uuid, tag in tags.items():
                tag_list.append(tag.get('title'))
        watch_tag = ', '.join(tag_list)
    else:
        watch_title = 'Change Detection'
        watch_tag = ''

    watch_url = n_object['watch_url']

    # Build URLs manually instead of using url_for() to avoid requiring a request context
    # This allows notifications to be processed in background threads
    uuid = n_object['uuid']

    if n_object.get('timestamp_from') and n_object.get('timestamp_to'):
        # Include a link to the diff page with specific versions
        diff_url = f"{ext_base_url}diff/{uuid}?from_version={n_object['timestamp_from']}&to_version={n_object['timestamp_to']}"
    else:
        diff_url = f"{ext_base_url}diff/{uuid}"

    preview_url = f"{ext_base_url}preview/{uuid}"
    edit_url = f"{ext_base_url}edit/{uuid}"

    # @todo test that preview_url is correct when running in not-null mode?
    # if not, first time app loads i think it can set a flask context
    n_object.update(
        {
            'base_url': ext_base_url,
            'diff_url': diff_url,
            'preview_url': preview_url, #@todo include 'version='
            'edit_url': edit_url, #@todo also pause, also mute link
            'watch_tag': watch_tag if watch_tag is not None else '',
            'watch_title': watch_title if watch_title is not None else '',
            'watch_url': watch_url,
            'watch_uuid': n_object['uuid'],
        })

    if watch:
        n_object.update(datastore.data['watching'].get(n_object['uuid']).extra_notification_token_values())

    return n_object
