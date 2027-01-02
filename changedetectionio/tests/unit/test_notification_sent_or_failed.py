"""A notification is sent or failed by what the service did with it, never by the words in the sender's log (#4989).

A delivered one that is taken for failed is retried, and arrives several times.
"""

import smtplib
from types import SimpleNamespace

import pytest
import requests

MAIL = 'mailto://someuser:pass@example.com?from=me@example.com&to=you@example.com'


@pytest.fixture
def send(monkeypatch):
    from changedetectionio.notification.handler import process_notification
    from changedetectionio.notification_service import NotificationContextData

    monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'true')

    def _send(*urls, title='A title'):
        return process_notification(NotificationContextData({
            'notification_urls': list(urls),
            'notification_title': title,
            'notification_body': 'A body',
            'notification_format': 'text',
            'tokens_rendered': True,
        }), SimpleNamespace(data={'watching': {}, 'settings': {'application': {'active_base_url': 'http://localhost'}}}))

    return _send


@pytest.fixture
def mailbox(monkeypatch):
    """A mail server that takes everything, or refuses the message when 'refuse' is set"""
    box = SimpleNamespace(received=[], refuse=None)

    def sendmail(self, from_addr, to_addrs, msg, *args, **kwargs):
        if box.refuse:
            raise box.refuse
        box.received.append(msg)
        return {}

    monkeypatch.setattr(smtplib.SMTP, 'connect', lambda self, *a, **k: (220, b'ok'))
    monkeypatch.setattr(smtplib.SMTP, 'starttls', lambda self, *a, **k: (220, b'ok'))
    monkeypatch.setattr(smtplib.SMTP, 'login', lambda self, *a, **k: (235, b'ok'))
    monkeypatch.setattr(smtplib.SMTP, 'quit', lambda self, *a, **k: (221, b'ok'))
    monkeypatch.setattr(smtplib.SMTP, 'sendmail', sendmail)
    return box


@pytest.fixture
def webhook(monkeypatch):
    """A web service that answers with 'status'"""
    hook = SimpleNamespace(received=[], status=200)

    def request(self, method, url, *args, **kwargs):
        hook.received.append(url)
        response = requests.Response()
        response.status_code = hook.status
        response._content = b''
        return response

    monkeypatch.setattr(requests.Session, 'request', request)
    return hook


def test_delivered_mail_with_a_deprecated_option_is_sent(send, mailbox):
    sent = send(MAIL + '&name=Someone')
    assert len(mailbox.received) == 1
    # Still there to read in the attempt's "Full log"
    assert 'DEPRECATION WARNING' in sent[0]['sender_log']


def test_mail_the_server_refused_is_failed(send, mailbox):
    """The sender only logs this as a WARNING"""
    mailbox.refuse = smtplib.SMTPDataError(550, b'5.7.1 rejected by DMARC policy')
    with pytest.raises(Exception, match='Sending email to .* failed|Connection error'):
        send(MAIL)


@pytest.mark.parametrize('word', ['ERROR', 'WARNING'])
def test_words_of_the_page_do_not_fail_a_delivered_notification(send, webhook, word):
    sent = send('json://example.com/hook', title=f'Status page: {word} 42')
    assert len(webhook.received) == 1
    assert word in sent[0]['sender_log'], "The sender logs the message, or this proves nothing"


def test_service_that_answers_with_an_error_is_failed(send, webhook):
    webhook.status = 500
    with pytest.raises(Exception, match='error=500'):
        send('json://example.com/hook')


def test_url_that_cannot_be_loaded_is_failed(send):
    with pytest.raises(Exception, match='ERROR'):
        send('nosuchservice://example.com/')


def test_one_failed_url_of_several_is_a_failure(send, webhook):
    """Also when the last one was sent"""
    with pytest.raises(Exception, match='ERROR'):
        send('nosuchservice://example.com/', 'json://example.com/hook')
    assert len(webhook.received) == 1
