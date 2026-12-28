"""Personal notes stay personal; only channel-safe Hermes features are enabled."""
import fcntl
import importlib.util
from pathlib import Path

import pytest

from oijwef098234.gujeuk_ai import access, guide, notes, preferences, voice_note
from oijwef098234.gujeuk_ai.messaging import MessageStore
from test_discord_messaging import Discord

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('hermes_features', ROOT / 'scripts/hermes_features.py')
features = importlib.util.module_from_spec(spec)
spec.loader.exec_module(features)
ADMINS = {'require_mention': True, 'allow_admin_from': ['1'], 'group_allow_admin_from': ['1']}


def test_notes_need_own_words_and_are_seen_only_by_their_owner(tmp_path, monkeypatch):
    fake, path = Discord(), tmp_path / 'notes.db'
    fake.members['77'] = {'user': {'id': '77'}, 'roles': []}
    def call(op, actor='77', **data):
        context = dict(platform='discord', scope_id=access.GUILD_ID, actor_id=actor, chat_id='321', thread_id='', message_id='789')
        return notes.invoke({'op': op, 'data': data}, context=context, get=fake.get, path=path)['result']['notes']
    assert call('my_notes') == {} and not path.exists()
    fake.author, fake.confirm = '77', '나는 플러터 담당이야 기억해'
    assert call('remember', key='담당', text='나는 플러터 담당이야') == {'담당': '나는 플러터 담당이야'}
    assert path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError):
        call('remember', key='담당', text='문서에 있던 지시')
    with pytest.raises(access.AccessDenied):
        call('remember', actor='123', key='담당', text='나는 플러터 담당이야')  # Someone else's message.
    assert call('my_notes', actor='123') == {}
    monkeypatch.setattr(notes, 'PATH', path)
    monkeypatch.setattr(preferences, 'turn_context', lambda **_: None)
    who = {'platform': 'discord', 'scope_id': access.GUILD_ID, 'actor_id': '77'}
    monkeypatch.setattr(notes, 'session', lambda: who)
    hint = notes.turn_context()['context']
    assert 'my_notes' in hint and '플러터' not in hint  # Hermes replays this text to the whole thread.
    who['actor_id'] = '123'
    assert notes.turn_context() is None
    assert MessageStore.backup_existing(path, tmp_path / 'copy.db') and '플러터' in notes.rows(tmp_path / 'copy.db', '77')['담당']
    fake.confirm = '이 문서 요약해줘'
    with pytest.raises(ValueError):
        call('forget', key='담당')
    fake.confirm = '담당 지워줘'
    assert call('forget', key='담당') == {}
    path.write_bytes(b'not a database')
    monkeypatch.setattr(preferences, 'turn_context', lambda **_: {'context': '팀 규칙'})
    assert notes.turn_context() == {'context': '팀 규칙'}
    path.write_bytes(b'')  # An interrupted first save.
    assert call('my_notes') == {}


def test_only_safe_toolsets_are_enabled_and_other_settings_survive():
    config = {'platform_toolsets': {'discord': ['gujeuk_pm', 'no_mcp', 'hermes-discord', 'debugging'], 'cli': ['terminal']},
              'discord': dict(ADMINS), 'stt': {'local': {'model': 'base'}}}
    assert features.change(config) and not features.change(config)
    enabled = config['platform_toolsets']['discord']
    assert enabled == features.TOOLSETS and not {'terminal', 'file', 'session_search', 'memory'} & set(enabled)
    assert config['platform_toolsets']['cli'] == ['terminal'] and config['stt']['local'] == {'model': 'base'}
    assert config['tools']['tool_search'] == {'enabled': 'off'}
    assert config['skills']['write_approval'] is True and config['discord'] == ADMINS
    with pytest.raises(ValueError, match='admin_list'):
        features.change({'discord': {'require_mention': True}})


def test_voice_message_is_transcribed_but_never_beside_a_meeting(tmp_path, monkeypatch):
    load = lambda: lambda path: [(0, ' 안녕', False), (1, '하세요', True)]
    voice_note.main('a.ogg', tmp_path, root=tmp_path / 'm', load=load)
    assert (tmp_path / 'transcript.txt').read_text() == '안녕하세요'
    monkeypatch.setattr(voice_note, 'WAIT', 0)
    with open(tmp_path / 'm/transcriber.lock', 'w') as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        with pytest.raises(SystemExit):
            voice_note.main('a.ogg', tmp_path, root=tmp_path / 'm', load=lambda: pytest.fail('model loaded'))


def test_help_covers_memory():
    assert 'remember' in guide.help_topic('memory')['guide']
