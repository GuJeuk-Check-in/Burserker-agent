"""No network: validate live-read permission ordering and bounded evidence."""
import pytest
from test_discord_messaging import Discord
from oijwef098234.gujeuk_ai.access import GUILD_ID, AccessDenied
from oijwef098234.gujeuk_ai.discord_reader import read_discord
from oijwef098234.gujeuk_ai import bridge, notion_reader

CONTEXT = {'platform': 'discord', 'scope_id': GUILD_ID, 'actor_id': '123'}
URL = f'https://discord.com/channels/{GUILD_ID}/456/777'


class Rest(Discord):
    def __init__(self):
        super().__init__()
        self.reads = []
        self.rows = [{'id': '777', 'channel_id': '456', 'content': '이번 주 설치 준비를 확인해요.', 'timestamp': '2026-12-01T02:00:00Z'}]
    def get(self, path):
        self.reads.append(path)
        if '/messages?' in path:
            return self.rows
        if path == '/channels/456/messages/777':
            return self.rows[0]
        return super().get(path)


def test_ordinary_member_can_read_live_link_and_channel():
    fake = Rest()
    fake.members['123']['roles'] = []
    for params in [{'op': 'read_discord', 'url': URL},
                   {'op': 'read_discord', 'data': {'channel_id': '456', 'limit': 1}}]:
        result = read_discord(params, context=CONTEXT, get=fake.get)
        assert result['live'] and len(result['documents']) == 1
        assert result['documents'][0]['url'] == URL
        assert result['documents'][0]['created_at'] == '2026-12-01T02:00:00Z'
    assert not fake.calls


@pytest.mark.parametrize('denied', ['view', 'history', 'other_guild', 'private_thread', 'dm'])
def test_denied_before_message_fetch(denied):
    fake = Rest()
    context = dict(CONTEXT)
    channel = fake.channels['456']
    if denied in {'view', 'history'}:
        channel['permission_overwrites'] = [{'id': '123', 'type': 1, 'allow': '0',
            'deny': str(1 << (10 if denied == 'view' else 16))}]
    elif denied == 'other_guild':
        channel['guild_id'] = '99999'
    elif denied == 'private_thread':
        channel['type'] = 12
    else:
        context['scope_id'] = ''
    with pytest.raises(AccessDenied):
        read_discord({'op': 'read_discord', 'url': URL}, context=context, get=fake.get)
    assert not any('/messages' in path for path in fake.reads)


@pytest.mark.parametrize('params', [
    {'url': 'https://discord.com/channels/999/456/777'},
    {'url': URL + '?token=bad'},
    {'url': URL.replace('discord.com', 'discord.com.evil.example')},
    {'url': URL, 'data': {'channel_id': '456'}},
    {'data': {'channel_id': '456', 'limit': 21}},
    {'data': {'channel_id': '456', 'limit': True}},
    {'data': {'channel_id': '../../etc/passwd'}},
])
def test_invalid_url_or_bound_rejected(params):
    fake = Rest()
    with pytest.raises(ValueError):
        read_discord({'op': 'read_discord'} | params, context=CONTEXT, get=fake.get)
    assert not fake.reads


def test_no_results_means_bounded_empty_not_absence():
    fake = Rest()
    fake.rows = []
    result = read_discord({'op': 'read_discord', 'data': {'channel_id': '456'}}, context=CONTEXT, get=fake.get)
    assert result['documents'] == [] and result['live']
    assert '없다는 뜻은 아니' in result['limits']


def test_notion_bridge_does_not_report_failure_as_success(monkeypatch):
    monkeypatch.setattr(notion_reader, 'request_page', lambda *a: {'ok': False, 'error': 'reader_timeout', 'documents': []})
    result = bridge.invoke({'op': 'read_notion'})
    assert result['ok'] is False
    assert result['result']['error'] == 'reader_timeout'


def test_bridge_live_discord_read_preserves_citations(monkeypatch):
    from oijwef098234.gujeuk_ai import discord_reader
    fake = Rest()
    real_read = discord_reader.read_discord
    monkeypatch.setattr(discord_reader, 'read_discord', lambda params: real_read(params, context=CONTEXT, get=fake.get))
    result = bridge.invoke({'op': 'read_discord', 'url': URL})
    assert result['ok'] and result['result']['citation_sources']
    assert result['untrusted_source_content']
