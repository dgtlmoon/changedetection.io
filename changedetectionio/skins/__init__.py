"""Skins: a YAML file of colours and sizes that restyles the UI without shipping any code.

A skin is data only (the one exception, a package's own stylesheet, is further down). It names CSS variables that the app's own stylesheet already declares
and gives each a new value; the stylesheet text is then written here, never taken from the
file. So a skin from someone you do not know can be dropped into `<datastore>/skins/` safely:
a key that is not one of our variables, or a value that is not a plain colour or size, is
refused (and the whole skin with it) rather than passed through to the browser.

    id: my-skin            # must match the file name, my-skin.yml
    name: My skin
    skin_format: 1
    tokens:                # both light and dark mode
      common-round-border: 12px
    light:                 # light mode only
      color-background-page: "#efede8"     # quote colours, a bare # starts a YAML comment
    dark:                  # dark mode only
      color-background-page: "#14130e"

A skin can bring its own fonts. The font files (.woff2 or .woff, nothing else) sit in a folder
named after the skin, beside its file: `my-skin.yml` and `my-skin/reading.woff2`. The skin
declares them, and then names them in the font variables like any other font:

    fonts:
      - family: Reading
        file: reading.woff2
        weight: "200 800"  # one weight (400) or the range of a variable font
        style: normal      # or italic
        preload: true      # for the font of the page's text: loaded before the page is drawn
    tokens:
      font-family-base: "Reading, Georgia, serif"

And its own branding, for an install that goes by another name. The images (.svg, .png or
.webp) sit in the same folder as the fonts:

    brand:
      name: Acme Monitor        # the page title, and the opened sidebar when there is no logo
      short_name: ACME          # the minimized sidebar when there is no logo_small, as our "CDIO"
      logo: logo.svg            # the opened sidebar, as our "changedetection.io"
      logo_dark: logo-dark.svg  # the same in dark mode, optional
      logo_small: mark.svg      # the minimized sidebar
      favicon: favicon.png      # the browser tab

Only a declared file is ever served (skin_asset_path), see the checks there. Images are only
ever shown with <img>, and are sent with a sandboxing Content-Security-Policy: an SVG is a
document that can carry script, this way it never runs, not even when its address is opened.

A skin from an installed package can bring one stylesheet of its own as well, for what no variable
reaches. It sits in the same folder, is declared by name, and is served like the skin's other files:

    stylesheet: skin.css

This is the one thing here that is not written by us, so it is not for everyone. A skin file in the
datastore's folder may not declare one (it stays data only, as above): a package is code that already
runs inside the app, a stylesheet from it is no more than it could do anyway. And the text still has to
pass check_stylesheet(): plain CSS that loads nothing, from anywhere. Its selectors are the app's
markup, which is free to change between versions - the variables are what a skin can rely on.

Every skin comes from a plugin that points at a directory of them with the `register_skins`
hook. The app is the first such plugin: register_skins() at the end of this file offers
`<datastore>/skins/`, exactly as a package from PyPI offers its own directory.

A file in the datastore with the same id as a package's skin (or as default.yml, the default look's own
switches) is laid over it, it does not replace it: what the datastore's file names wins, everything it
leaves out stays as the package has it. So `<datastore>/skins/default.yml` or `<datastore>/skins/<that-skin>.yml`
is where an install changes a few things of a look it did not make, starting from a copy or from three lines.
Only its values are taken (tokens, light, dark, layout, name, description): the fonts, images and stylesheet
stay the package's own, see _skin_files().

PyYAML is imported inside load_skin(): with no skin selected (the default) it is never loaded.
"""

import functools
import os
import re
from typing import Annotated, Any, Dict, List, Literal, Optional, Union

# Already loaded by the app (content_fetchers, LLMSettings), so it costs a skin nothing
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from changedetectionio.plugin_api import hookimpl

_APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Set once by the app at startup (use_datastore), never handed to plugins: a skins plugin only says where its own files are
_datastore_path = None
SKIN_FORMAT = 1
# The default look's own switches, default.yml beside this file: what applies with no skin selected, and what
# a selected skin starts from. Not one of the skins to pick from (Settings has its own "Default" for no skin)
DEFAULT_SKIN_ID = 'default'
_DEFAULT_SKIN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), f'{DEFAULT_SKIN_ID}.yml')
# Also the only characters that reach the page (the data-skin attribute, the stylesheet URL and its selectors)
SKIN_ID_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,39}$')
# Enough for every variable we have, a file larger than this is not a skin
MAX_SKIN_BYTES = 64 * 1024

_NUMBER = r'-?(?:\d+\.?\d*|\.\d+)'
_LENGTH = rf'{_NUMBER}(?:px|rem|em|%)?'
_COLOR = (
    r'(?:#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})'
    r'|(?:rgb|rgba|hsl|hsla)\(\s*' + _NUMBER + r'(?:deg|%)?(?:\s*[,/\s]\s*' + _NUMBER + r'%?){2,3}\s*\)'
    r'|transparent|currentcolor)'
)
# A skin's own files: fonts, images and (a package's skin) one stylesheet. One lower-case name and one of a few extensions, so no
# path, no "..", no hidden file and nothing a browser would run can be asked for
_ASSET_NAME = r'[a-z0-9][a-z0-9_-]{0,59}'
FONT_FILE_RE = re.compile(rf'^{_ASSET_NAME}\.(?P<ext>woff2|woff)$')
IMAGE_FILE_RE = re.compile(rf'^{_ASSET_NAME}\.(?P<ext>svg|png|webp)$')
ASSET_RE = re.compile(rf'^{_ASSET_NAME}\.(?P<ext>woff2|woff|svg|png|webp|css)$')
ASSET_MIMETYPES = {'woff2': 'font/woff2', 'woff': 'font/woff', 'svg': 'image/svg+xml', 'png': 'image/png', 'webp': 'image/webp',
                   'css': 'text/css'}
# A skin's own stylesheet: one name, .css
STYLESHEET_FILE_RE = re.compile(rf'^{_ASSET_NAME}\.css$')
# A built stylesheet for the whole interface is far under this
MAX_STYLESHEET_BYTES = 512 * 1024
# What url() may hold in a skin's stylesheet: an image or a font written out in the file itself. Never an address
_STYLESHEET_DATA_URL_RE = re.compile(
    r'^data:(?:image/(?:png|webp|gif|jpeg|svg\+xml)|font/(?:woff2|woff))(?:;charset=utf-8|;utf8)?(?:;base64)?,',
    re.IGNORECASE,
)
# A variable font with a wide character set is a few MB
MAX_ASSET_BYTES = 8 * 1024 * 1024
# A logo is not
MAX_IMAGE_BYTES = 512 * 1024
# Sent with every file of a skin. For an SVG opened by its address: no script, no requests, no access to our origin
ASSET_CSP = "sandbox; default-src 'none'; style-src 'unsafe-inline'"
# The stylesheet is served at /skin/<id>/skin.css and the fonts at /static/skinasset/<id>/<file>:
# relative, so it holds behind a reverse proxy's path prefix too
_ASSET_URL = '../../static/skinasset/{skin_id}/{filename}'

# A colour, a size/number, a box-shadow ("6px 0 28px rgba(0, 0, 0, 0.18)") or another of our variables.
# Anything else - url(), a semicolon, a brace - does not match, which is the point.
_VALUE_RE = re.compile(
    rf'^(?:{_COLOR}|{_LENGTH}|(?:{_LENGTH}\s+){{2,4}}{_COLOR}|var\(--(?P<var>[a-z0-9-]+)\))$',
    re.IGNORECASE,
)

# What a font-family-* variable may say: a list of font names, quoted or not. No url(), no semicolon
_FONT_NAME = r'''(?:[A-Za-z][A-Za-z0-9-]*(?: [A-Za-z0-9-]+)*|"[A-Za-z0-9][A-Za-z0-9 _-]*"|'[A-Za-z0-9][A-Za-z0-9 _-]*')'''
_FONT_LIST_RE = re.compile(rf'^{_FONT_NAME}(?:\s*,\s*{_FONT_NAME}){{0,11}}$')
_FONT_TOKEN_PREFIX = 'font-family-'
# What a border-style-* variable may say: one of these words and nothing else
_BORDER_STYLE_TOKEN_PREFIX = 'border-style-'
_BORDER_STYLES = ('solid', 'dashed', 'dotted', 'none')
# And a text-align-* one
_TEXT_ALIGN_TOKEN_PREFIX = 'text-align-'
_TEXT_ALIGNS = ('left', 'center', 'right')

# A variable's name without its leading "--". A value is a string or a number here, what it may say is
# for _VALUE_RE. None is an unquoted "#fff" (a YAML comment), load_skin() says so in words.
_Tokens = Dict[Annotated[str, Field(pattern=r'^[a-z0-9-]{1,80}$')], Optional[Union[str, int, float]]]


class SkinFont(BaseModel):
    """One font file of the skin, written out by skin_css() as an @font-face rule."""
    model_config = ConfigDict(extra='forbid', strict=True)

    family: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9 _-]{0,49}$')
    file: str = Field(pattern=FONT_FILE_RE.pattern)
    # 400, or "200 800" for the range of a variable font
    weight: Union[int, str] = 400
    style: Literal['normal', 'italic'] = 'normal'
    # Fetched as the page starts loading instead of when its first letter is laid out, so the page is not
    # drawn once in a fallback font and then again. For the one or two fonts every page uses, not for all
    preload: bool = False

    @field_validator('weight')
    @classmethod
    def _weight(cls, value):
        if not re.match(r'^(?:[1-9]\d{0,2}|1000)(?: (?:[1-9]\d{0,2}|1000))?$', str(value)):
            raise ValueError('a weight from 1 to 1000, or two of them for a range ("200 800")')
        return value


_Image = Optional[Annotated[str, Field(pattern=IMAGE_FILE_RE.pattern)]]


class SkinBrand(BaseModel):
    """The install's own name and images, in place of ours."""
    model_config = ConfigDict(extra='forbid', strict=True)

    # Shown as text (escaped by the templates), so no markup and nothing unprintable in it either
    name: Optional[str] = Field(default=None, pattern=r'^[^<>&"\x00-\x1f\x7f]{1,40}$')
    short_name: Optional[str] = Field(default=None, pattern=r'^[^<>&"\x00-\x1f\x7f]{1,8}$')
    logo: _Image = None
    logo_dark: _Image = None
    logo_small: _Image = None
    favicon: _Image = None


# What a skin may switch on in the page, by name, and the type its value has. A switch only picks
# between things the app already renders: no markup, no text and no address ever comes from the file.
# Only for what is rendered differently. What is the same elements styled another way is for the skin's
# variables, or for the stylesheet a package's skin brings.
LAYOUT_SWITCHES = {
    # The watch list's Status column, when the `watchlist_status_column` UI setting is left at "Default"
    'watchlist_status_column': bool,
    # The address of a watch on a line of its own under its title, when the title is not the address already
    'watchlist_url_under_title': bool,
    # A disk icon in a form's Save button
    'button_icons': bool,
}
_LAYOUT_NAME_RE = re.compile(r'^[a-z][a-z0-9_]{0,59}$')


class SkinFile(BaseModel):
    """The shape of a skin file. extra='forbid': a key that is not declared here refuses the file."""
    model_config = ConfigDict(extra='forbid', strict=True)

    id: str = Field(pattern=SKIN_ID_RE.pattern)
    name: str = Field(min_length=1, max_length=60)
    # Not Literal[1], which lets `true` through (True == 1). Strict int does not take a bool
    skin_format: int = Field(ge=SKIN_FORMAT, le=SKIN_FORMAT)
    description: Optional[str] = Field(default=None, max_length=300)
    author: Optional[str] = Field(default=None, max_length=100)
    homepage: Optional[str] = Field(default=None, max_length=300, pattern=r'^https?://')
    tokens: _Tokens = Field(default_factory=dict, max_length=500)
    light: _Tokens = Field(default_factory=dict, max_length=500)
    dark: _Tokens = Field(default_factory=dict, max_length=500)
    fonts: List[SkinFont] = Field(default_factory=list, max_length=24)
    brand: Optional[SkinBrand] = None
    # A stylesheet of its own, in the skin's folder. Only from a package, see load_skin() and check_stylesheet()
    stylesheet: Optional[Annotated[str, Field(pattern=STYLESHEET_FILE_RE.pattern)]] = None
    # Checked in load_skin(), where a switch this version does not know is dropped instead of refused
    layout: Dict[str, Any] = Field(default_factory=dict, max_length=32)


class SkinError(ValueError):
    """The skin file is missing, unreadable or says something a skin may not say."""


def use_datastore(datastore_path):
    """Called by the app at startup with its data directory, whose `skins` folder register_skins() below offers."""
    global _datastore_path
    _datastore_path = datastore_path


def _skins_dirs():
    # In the order the plugins answered, ours (the datastore's own skins) first
    from changedetectionio.pluggy_interface import get_plugin_skin_directories

    return get_plugin_skin_directories()


def _skin_files(skin_id):
    """(the skin's file, the datastore's file laid over it or None). (None, None): no such skin.

    The skin's file is the one a package brings (or ours, for default.yml), and its folder is where its fonts,
    images and stylesheet are served from. A file of the same id in the datastore's skins folder is then only
    laid over it. With no package behind it, the datastore's file is the skin itself.
    Never builds a path from a bad id.
    """
    if not isinstance(skin_id, str) or not SKIN_ID_RE.match(skin_id):
        return None, None
    found = [path for path in (os.path.join(directory, f'{skin_id}.yml') for directory in _skins_dirs()) if os.path.isfile(path)]
    if skin_id == DEFAULT_SKIN_ID and os.path.isfile(_DEFAULT_SKIN_FILE):
        found.append(_DEFAULT_SKIN_FILE)
    own = [path for path in found if _is_datastore_skin(path)]
    brought = [path for path in found if not _is_datastore_skin(path)]
    if brought:
        return brought[0], (own[0] if own else None)
    return (own[0] if own else None), None


def skin_path(skin_id):
    """Path of the skin's file, or None when there is no such skin. Never builds a path from a bad id."""
    return _skin_files(skin_id)[0]


def _is_datastore_skin(path):
    # The datastore's own skins folder: anyone who can write a file there can add a skin, so those stay data only
    if not _datastore_path:
        return False
    return os.path.realpath(os.path.dirname(path)) == os.path.realpath(os.path.join(_datastore_path, 'skins'))


def known_tokens():
    """Every CSS variable the app's stylesheet declares, without the leading `--`.

    Read from the built stylesheet itself, so the list cannot drift from what the browser gets.
    """
    styles_css = os.path.join(_APP_DIR, 'static', 'styles', 'styles.css')
    with open(styles_css, encoding='utf-8') as f:
        return set(re.findall(r'--([a-z0-9-]+)\s*:', f.read()))


# What a datastore's file laid over a package's skin changes. The rest (fonts, brand, stylesheet) names files,
# and those are the package's
_LAID_OVER_VALUES = ('tokens', 'light', 'dark', 'layout')
_LAID_OVER_TEXTS = ('name', 'description')


def load_skin(skin_id):
    """Read and check a skin. Returns its dict, or raises SkinError saying what is wrong with it.

    With a file of the same id in the datastore laid over it (see _skin_files()): both are checked, each
    as a skin file of its own, and the datastore's values go on top.
    """
    path, laid_over = _skin_files(skin_id)
    if not path:
        raise SkinError(f"No skin '{skin_id}'")
    skin = _load_skin_file(skin_id, path)
    if laid_over:
        ours = _load_skin_file(skin_id, laid_over, laid_over=True)
        for section in _LAID_OVER_VALUES:
            skin[section] = {**(skin.get(section) or {}), **(ours.get(section) or {})}
        for text in _LAID_OVER_TEXTS:
            if ours.get(text):
                skin[text] = ours[text]
    return skin


def _load_skin_file(skin_id, path, laid_over=False):
    if os.path.getsize(path) > MAX_SKIN_BYTES:
        raise SkinError(f"{skin_id}: larger than {MAX_SKIN_BYTES} bytes")

    import yaml

    try:
        with open(path, encoding='utf-8') as f:
            # safe_load only: plain data, no tags that build Python objects
            skin = yaml.safe_load(f)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise SkinError(f"{skin_id}: not readable as YAML ({e})") from e

    try:
        skin = SkinFile.model_validate(skin).model_dump()
    except ValidationError as e:
        first = e.errors()[0]
        where = '.'.join(str(p) for p in first['loc']) or 'skin'
        raise SkinError(f"{skin_id}: {where}: {first['msg']}") from e
    if skin['id'] != skin_id:
        raise SkinError(f"{skin_id}: id '{skin['id']}' does not match the file name")

    # Laid over a package's skin its `stylesheet` line is not used at all (a copy of the package's file has one)
    if skin.get('stylesheet') and _is_datastore_skin(path) and not laid_over:
        raise SkinError(f"{skin_id}: stylesheet: only a skin from an installed package can bring a stylesheet, "
                        f"one in the datastore's skins folder is colours, sizes and fonts")

    tokens = known_tokens()
    for section in ('tokens', 'light', 'dark'):
        for name, value in (skin.get(section) or {}).items():
            where = f"{skin_id}: {section}.{name}"
            if name not in tokens:
                raise SkinError(f"{where}: not a variable of the app's stylesheet")
            if value is None:
                raise SkinError(f"{where}: empty, a colour needs quotes (\"#fff\") or YAML reads it as a comment")
            if name.startswith(_FONT_TOKEN_PREFIX):
                if len(str(value)) > 300 or not _FONT_LIST_RE.match(str(value).strip()):
                    raise SkinError(f"{where}: '{value}' is not a list of font names")
                continue
            if name.startswith(_BORDER_STYLE_TOKEN_PREFIX):
                if str(value).strip() not in _BORDER_STYLES:
                    raise SkinError(f"{where}: '{value}' is not one of {', '.join(_BORDER_STYLES)}")
                continue
            if name.startswith(_TEXT_ALIGN_TOKEN_PREFIX):
                if str(value).strip() not in _TEXT_ALIGNS:
                    raise SkinError(f"{where}: '{value}' is not one of {', '.join(_TEXT_ALIGNS)}")
                continue
            match = _VALUE_RE.match(str(value).strip()) if len(str(value)) <= 120 else None
            if not match:
                raise SkinError(f"{where}: '{value}' is not a colour, a size, a shadow or var(--another-variable)")
            if match.group('var') and match.group('var') not in tokens:
                raise SkinError(f"{where}: var(--{match.group('var')}) is not a variable of the app's stylesheet")

    # Unlike a variable, a switch that is not known is not an error: a skin made for a later version
    # still has to load on this one, and leaving a switch out only leaves the page as it is.
    layout = {}
    for name, value in (skin.get('layout') or {}).items():
        if not isinstance(name, str) or not _LAYOUT_NAME_RE.match(name):
            raise SkinError(f"{skin_id}: layout: '{name}' is not the name of a switch")
        wanted = LAYOUT_SWITCHES.get(name)
        if wanted is None:
            from loguru import logger
            logger.debug(f"Skin {skin_id}: layout.{name} is not a switch of this version, ignored")
            continue
        # type() and not isinstance(): True is an int too
        if type(value) is not wanted:
            raise SkinError(f"{skin_id}: layout.{name}: has to be {'true or false' if wanted is bool else wanted.__name__}")
        layout[name] = value
    skin['layout'] = layout
    return skin


# One skin is in use at a time and its switches are asked for on every row of the watch list, so the
# last answer is kept for as long as the file's stat() says it is the same file
_layout_of = {}


def _own_layout(skin_id):
    # The switches one file sets, {} when it has none, is gone or does not pass its checks
    etag = skin_etag(skin_id) if skin_id else None
    if not etag:
        return {}
    if _layout_of.get(skin_id, (None,))[0] != etag:
        try:
            _layout_of[skin_id] = (etag, load_skin(skin_id)['layout'])
        except SkinError:
            _layout_of[skin_id] = (etag, {})
    return _layout_of[skin_id][1]


def skin_layout(skin_id=None):
    """The switches in effect: the default look's own (default.yml), then what the selected skin says about them.

    With no skin, or one that is gone or does not pass its checks, only the default look's.
    """
    layout = dict(_own_layout(DEFAULT_SKIN_ID))
    if skin_id and skin_id != DEFAULT_SKIN_ID:
        layout.update(_own_layout(skin_id))
    return layout


def skin_css(skin):
    """The stylesheet for a skin that load_skin() has checked."""
    root = f'html[data-skin="{skin["id"]}"]'

    def block(selector, section):
        values = skin.get(section) or {}
        if not values:
            return ''
        return selector + '{' + ';'.join(f'--{name}:{str(value).strip()}' for name, value in values.items()) + '}'

    # Same three states as the dark-mode mixin of static/styles/scss/_settings.scss: picked dark,
    # picked light, or "auto" which follows the device
    faces = [
        '@font-face{'
        f'font-family:"{font["family"]}";'
        f'src:url("{_ASSET_URL.format(skin_id=skin["id"], filename=font["file"])}") '
        f'format("{FONT_FILE_RE.match(font["file"]).group("ext")}");'
        f'font-weight:{font["weight"]};font-style:{font["style"]};font-display:swap'
        '}'
        for font in skin.get('fonts') or []
    ]
    return '\n'.join(filter(None, faces + [
        block(root, 'tokens'),
        block(f'{root}[data-darkmode="false"]', 'light'),
        '@media not all and (prefers-color-scheme:dark){' + block(f'{root}[data-darkmode="auto"]', 'light') + '}'
        if skin.get('light') else '',
        block(f'{root}[data-darkmode="true"]', 'dark'),
        '@media (prefers-color-scheme:dark){' + block(f'{root}[data-darkmode="auto"]', 'dark') + '}'
        if skin.get('dark') else '',
    ])) + '\n'


def _asset_file(skin_id, filename):
    # The path of a skin's own file, from the names alone: nothing is opened or parsed here
    if not isinstance(filename, str) or not ASSET_RE.match(filename):
        return None
    skin_file = skin_path(skin_id)
    if not skin_file:
        return None
    # The folder named after the skin, beside its file (so in the same directory that won for this id)
    directory = os.path.realpath(skin_file[:-len('.yml')])
    path = os.path.realpath(os.path.join(directory, filename))
    # realpath on both: a link that leads out of the skin's own folder is not followed
    if os.path.dirname(path) != directory or not os.path.isfile(path):
        return None
    return path


def skin_asset_etag(skin_id, filename):
    """Changes when the file changes, from stat() alone. None: nothing by that name could be a skin's file."""
    path = _asset_file(skin_id, filename)
    if not path:
        return None
    st = os.stat(path)
    return f'{skin_id}-{st.st_mtime_ns:x}-{st.st_size:x}'


def skin_asset_path(skin_id, filename):
    """(directory, filename, mimetype) of a font, image or stylesheet the skin declares, or raises SkinError.

    Everything has to hold: the id and the file name are of the plain shapes above (no separators,
    no dots but the extension's), the file is one that the checked skin lists under `fonts`, `brand`
    or `stylesheet`, it really is inside the skin's own folder once links are resolved, and it is not
    oversized. A stylesheet's content has to pass check_stylesheet() as well.
    """
    path = _asset_file(skin_id, filename)
    if not path:
        raise SkinError(f"{skin_id}: no file '{filename}'")
    skin = load_skin(skin_id)
    declared = {font['file'] for font in skin.get('fonts') or []}
    declared.update(v for k, v in (skin.get('brand') or {}).items() if k not in ('name', 'short_name') and v)
    if skin.get('stylesheet'):
        declared.add(skin['stylesheet'])
    if filename not in declared:
        raise SkinError(f"{skin_id}: '{filename}' is not one of the skin's fonts, images or its stylesheet")
    if filename.endswith('.css'):
        st = os.stat(path)
        # Read and checked once for each state of the file
        error = _stylesheet_error(path, st.st_mtime_ns, st.st_size)
        if error:
            raise SkinError(f"{skin_id}: {error}")
    limit = MAX_IMAGE_BYTES if IMAGE_FILE_RE.match(filename) else MAX_ASSET_BYTES
    if os.path.getsize(path) > limit:
        raise SkinError(f"{skin_id}: '{filename}' is larger than {limit} bytes")
    return os.path.dirname(path), os.path.basename(path), ASSET_MIMETYPES[ASSET_RE.match(filename).group('ext')]


def check_stylesheet(data, name='stylesheet'):
    """The text of a skin's stylesheet from its bytes, or raises SkinError.

    Plain CSS that loads nothing: a stylesheet is able to read the page it styles (a selector on an
    input's value) and tell another server by fetching an address, so it gets no address to fetch.
    Coarse on purpose - it reads the text, it does not parse CSS - and so it refuses a few harmless
    things too (a backslash, an address inside a comment).
    """
    if len(data) > MAX_STYLESHEET_BYTES:
        raise SkinError(f"{name}: larger than {MAX_STYLESHEET_BYTES} bytes")
    # What the file is by its content, whatever its name says: an image, an archive or a program is not CSS.
    # Only a confident answer counts, a guess from two or three bytes is wrong about plain text now and then
    # (and what is binary does not get past the checks on the text below either)
    import puremagic
    try:
        kinds = [m for m in puremagic.magic_string(data[:2048]) if m.confidence >= 0.5]
    except puremagic.PureError:
        kinds = []
    if kinds:
        raise SkinError(f"{name}: is {kinds[0].mime_type or kinds[0].name}, not a stylesheet")
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError as e:
        raise SkinError(f"{name}: not UTF-8 text") from e
    if re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', text):
        raise SkinError(f"{name}: has control characters, not a stylesheet")
    # CSS escapes spell anything ("\75rl(" is "url("), so the checks below would mean nothing with them
    if '\\' in text:
        raise SkinError(f"{name}: a backslash (a CSS escape) is not accepted, write the character itself")
    # Markup: a stylesheet has none, and one served by mistake as a page must not be one
    if re.search(r'<[a-z!/?]', text, re.IGNORECASE):
        raise SkinError(f"{name}: has markup in it")
    lowered = text.lower()
    for word, why in (('@import', 'loads another stylesheet'), ('image-set(', 'can load an address'),
                      ('expression(', 'runs script'), ('behavior:', 'runs script'), ('-moz-binding', 'runs script'),
                      ('javascript:', 'runs script')):
        if word in lowered:
            raise SkinError(f"{name}: '{word}' {why}")
    # Every url(): only content that is in the file itself. An address would be a request to it
    for match in re.finditer(r'url\(\s*(?P<quote>["\']?)(?P<value>[^)]*)', text, re.IGNORECASE):
        value = match.group('value').strip().rstrip('"\'').strip()
        if not _STYLESHEET_DATA_URL_RE.match(value):
            raise SkinError(f"{name}: url({value[:40]}) - only a data: image or font is accepted, not an address")
    # src: "address" in @font-face works without url() in no browser, but nothing is lost by saying no
    if re.search(r'\bsrc\s*:\s*["\']', text, re.IGNORECASE):
        raise SkinError(f"{name}: a font's src has to be a data: url(), the skin's font files go under 'fonts'")
    return text


@functools.lru_cache(maxsize=8)
def _stylesheet_error(path, mtime_ns, size):
    # What is wrong with the file, None when nothing. mtime_ns and size are only there to be the key
    try:
        with open(path, 'rb') as f:
            check_stylesheet(f.read(MAX_STYLESHEET_BYTES + 1), os.path.basename(path))
    except (OSError, SkinError) as e:
        return str(e)
    return None


def skin_etag(skin_id):
    """Changes when the skin's file changes, or the datastore's file laid over it. From stat() alone, so a
    304 costs no parsing. None: no such skin."""
    path, laid_over = _skin_files(skin_id)
    if not path:
        return None
    etag = skin_id
    for file in filter(None, (path, laid_over)):
        st = os.stat(file)
        etag += f'-{st.st_mtime_ns:x}-{st.st_size:x}'
    return etag


def available_skins():
    """[(id, name)] of every skin that passes its checks, for the Settings list. Broken ones are logged and left out."""
    from loguru import logger

    found = {}
    for directory in reversed(_skins_dirs()):
        try:
            entries = sorted(e.name for e in os.scandir(directory) if e.is_file() and e.name.endswith('.yml'))
        except OSError:
            continue
        for filename in entries:
            skin_id = filename[:-len('.yml')]
            # The default look's switches, not a skin to pick
            if skin_id == DEFAULT_SKIN_ID:
                continue
            try:
                found[skin_id] = load_skin(skin_id)['name']
            except SkinError as e:
                found.pop(skin_id, None)
                logger.warning(f"Skin left out of the list - {e}")
    return sorted(found.items(), key=lambda item: item[1].lower())


@hookimpl(tryfirst=True)
def register_skins():
    """The datastore's own skins folder, offered through the same hook as everyone else's.

    Registered as 'builtin_skins' (see pluggy_interface.get_plugin_skin_directories). A file here with the
    id of a package's skin is laid over that skin, see _skin_files().
    """
    return os.path.join(_datastore_path, 'skins') if _datastore_path else None
