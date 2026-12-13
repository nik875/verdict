"""The links behind a card's "Open thread" button."""
from app.connectors import SlackAccount
from app.pipeline import gmail_links


class _Client:
    def call(self, method, **_):
        if method == 'auth.test':
            return {'ok': True, 'team_id': 'T1', 'team': 'Acme', 'user_id': 'U1', 'url': 'https://acme.slack.com/'}
        return {'ok': True, 'members': [], 'channels': []}


def test_slack_permalink_top_level_message():
    sa = SlackAccount('slack:acme', _Client())
    assert sa.permalink('C9', '1700000000.000100') == 'https://acme.slack.com/archives/C9/p1700000000000100'


def test_slack_permalink_reply_opens_in_its_thread():
    sa = SlackAccount('slack:acme', _Client())
    assert sa.permalink('C9', '1700000005.000200', '1700000000.000100') == (
        'https://acme.slack.com/archives/C9/p1700000005000200?thread_ts=1700000000.000100&cid=C9')
    # a thread's parent is itself a top-level message
    assert '?' not in sa.permalink('C9', '1700000000.000100', '1700000000.000100')


def test_gmail_links_pin_the_account_and_find_archived_threads():
    web, app = gmail_links('18c0ffee', 'chris+x@example.com')
    assert web == 'https://mail.google.com/mail/?authuser=chris%2Bx%40example.com#all/18c0ffee'
    assert app == 'googlegmail:///cv=18c0ffee/accountId=1'
    assert gmail_links('18c0ffee', None)[0] == 'https://mail.google.com/mail/u/0/#all/18c0ffee'
