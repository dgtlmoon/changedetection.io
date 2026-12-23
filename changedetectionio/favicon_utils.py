"""
Favicon utilities for changedetection.io
Handles favicon MIME type detection with caching
"""

import os
from functools import lru_cache


@lru_cache(maxsize=1000)
def get_favicon_mime_type(filepath):
    """
    Detect MIME type of favicon by reading file content using puremagic.
    Results are cached to avoid repeatedly reading the same files.

    Args:
        filepath: Full path to the favicon file

    Returns:
        MIME type string (e.g., 'image/png')
    """
    mime = None

    try:
        import puremagic
        with open(filepath, 'rb') as f:
            # All of it (bump_favicon() caps the size): an SVG that opens with <?xml is only told apart
            # from any other XML by the </svg> at its end
            content_bytes = f.read()

        detections = puremagic.magic_string(content_bytes)
        if detections:
            mime = detections[0].mime_type
    except Exception:
        pass

    # Fallback to mimetypes if puremagic fails
    if not mime:
        import mimetypes
        mime, _ = mimetypes.guess_type(filepath)

    # Final fallback based on extension
    if not mime:
        mime = 'image/x-icon' if filepath.endswith('.ico') else 'image/png'

    return mime


def favicon_response(data_dir, favicon_filename):
    """The answer for a saved favicon, the UI's and the API's, or None when the file turns out to be text.

    The type is part of the ETag: a 304 doesn't carry a Content-Type, so a browser holding a copy that was sent
    with the wrong one would go on using it for as long as the file itself stayed the same."""
    from flask import make_response, send_from_directory

    filepath = os.path.join(data_dir, favicon_filename)
    mime = get_favicon_mime_type(filepath)
    if 'text' in mime:
        return None

    stat = os.stat(filepath)
    response = make_response(send_from_directory(data_dir, favicon_filename,
                                                 etag=f"{stat.st_mtime}-{stat.st_size}-{mime}"))
    response.headers['Content-type'] = mime
    response.headers['Cache-Control'] = 'max-age=300, must-revalidate'  # Cache for 5 minutes, then revalidate
    return harden_favicon_response(response)


def harden_favicon_response(response):
    """A favicon is a file from the watched site, served from our own origin. An SVG one can hold script, which
    runs when the address is opened as a page (in an <img> it never does). The sandbox takes that away, whatever
    the type turns out to be, and the type we worked out is the one the browser has to go by."""
    response.headers['Content-Security-Policy'] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response
