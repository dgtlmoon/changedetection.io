"""Unit tests for ContentProcessor.preprocess_pdf, using a stub converter instead of pdftohtml."""

import os
import stat
import subprocess
import sys

import pytest

from changedetectionio.processors.text_json_diff import processor

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="the stub converter relies on the POSIX executable bit and shebang"
)

STUB_CONVERTER = """#!{python}
import sys
import time

data = sys.stdin.buffer.read()

if b"SLOW" in data:
    # Never finish and never close stdout, which is the case that used to pin a worker.
    while True:
        time.sleep(0.2)

sys.stdout.buffer.write(b"<html><body><p>converted</p></body></html>")
sys.stdout.flush()
"""


@pytest.fixture
def stub_converter(tmp_path, monkeypatch):
    path = tmp_path / "stub_pdftohtml"
    path.write_text(STUB_CONVERTER.format(python=sys.executable))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PDF_TO_HTML_TOOL", str(path))
    return path


def make_processor():
    return processor.ContentProcessor(fetcher=None, watch=None, filter_config=None, datastore=None)


def test_converted_html_gets_checksum_metadata(stub_converter):
    result = make_processor().preprocess_pdf(b"%PDF-1.4 fake")

    assert "<p>converted</p>" in result
    assert "Document checksum" in result
    assert result.index("Document checksum") < result.index("</body>")


def test_slow_converter_is_stopped_by_the_timeout(stub_converter, monkeypatch):
    monkeypatch.setattr(processor, "PDF_TO_HTML_TIMEOUT_SECONDS", 1)

    with pytest.raises(subprocess.TimeoutExpired):
        make_processor().preprocess_pdf(b"SLOW")
