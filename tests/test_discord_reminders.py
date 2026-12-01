"""Generic reminders use real SQLite and fake Discord only."""
from datetime import datetime
import json
import pytest
from test_discord_messaging import Discord
from test_discord_schedules import Engine, Workspace, CLOCK
from oijwef098234.gujeuk_ai import schedules as s
from oijwef098234.gujeuk_ai.messaging import Targets


CONTEXT = {'platform': 'discord', 'scope_id': s.GUILD_ID, 'actor_id': '123',
           'chat_id': '321', 'thread_id': '', 'message_id': '789'}
BASE = {'channel_id': '456', 'content': '설치 준비를 확인해 주세요.'}


@pytest.mark.parametrize('repeat,clock_fields', [
    ('once', {'run_at': '2026-11-24T12:00:00+09:00'}),
    ('daily', {'hour': 12, 'minute': 0}),
    ('weekly', {'weekday': 1, 'hour': 12, 'minute': 0}),
])
def test_prepare_human_confirmation_dispatch_and_receipt(tmp_path, monkeypatch, repeat, clock_fields):
    fake, engine, workspace = Discord(), Engine(), Workspace()
    path = tmp_path/'outbox.db'
    monkeypatch.setattr(s.time, 'time', lambda: CLOCK-120)
    params = {'op': 'prepare_schedule', 'request_id': 'reminder',
              'data': BASE | {'repeat': repeat} | clock_fields}
    preview = s.invoke(params, context=CONTEXT, get=fake.get, path=path)['result']
    assert preview['preview']['mode'] == 'reminder'
    assert not fake.calls
    assert s.invoke(params, context=CONTEXT, get=fake.get, path=path)['result']['schedule_id'] == preview['schedule_id']
    activate = {'op': 'activate_schedule', 'data': {'schedule_id': preview['schedule_id']}}
    with pytest.raises(PermissionError):
        s.invoke(activate, context=CONTEXT, get=fake.get, path=path)
    fake.confirm = preview['confirmation']
    assert s.invoke(activate, context=CONTEXT, get=fake.get, path=path)['ok']
    store = s.ScheduleStore(path)
    try:
        assert not s.dispatch(store, workspace, engine, get=fake.get, write=fake.write, clock=CLOCK-1)
        preview = s.dispatch(store, workspace, engine, get=fake.get, write=fake.write, clock=CLOCK, dry_run=True)
        assert preview[0]['sent'] is False and not fake.calls
        result = s.dispatch(store, workspace, engine, get=fake.get, write=fake.write, clock=CLOCK)
        assert result[0]['state'] == 'sent'
        assert len(fake.calls) == 1 and fake.calls[0][2]['content'] == BASE['content']
        assert not engine.prompts and not workspace.queries
        assert not s.dispatch(store, workspace, engine, get=fake.get, write=fake.write, clock=CLOCK)
        assert store.records()[0]['state'] == ('completed' if repeat == 'once' else 'active')
        if repeat != 'once':
            later = CLOCK + (86400 if repeat == 'daily' else 7*86400)
            assert s.dispatch(store, workspace, engine, get=fake.get, write=fake.write, clock=later)[0]['state'] == 'sent'
    finally:
        store.close()


@pytest.mark.parametrize('data', [
    {'repeat': 'once', 'run_at': '2026-11-24T12:00:00'},
    {'repeat': 'once', 'run_at': '2026-11-24T11:00:00+09:00'},
    {'repeat': 'once', 'run_at': 'bad'},
    {'repeat': 'once'},
    {'repeat': 'daily', 'hour': True, 'minute': 0},
    {'repeat': 'daily', 'hour': 24, 'minute': 0},
    {'repeat': 'daily', 'hour': 12, 'minute': 0, 'weekday': 1},
    {'repeat': 'weekly', 'hour': 12, 'minute': 0, 'weekday': 7},
    {'repeat': 'hourly', 'hour': 12, 'minute': 0},
    {'repeat': 'daily', 'hour': 12, 'minute': 0, 'command': 'touch /tmp/unsafe'},
    {'repeat': 'daily', 'hour': 12, 'minute': 0, 'content': '@everyone 확인'},
])
def test_invalid_reminder_rejected(data):
    fake = Discord()
    with pytest.raises(ValueError):
        s.reminder_config(BASE | data, Targets('123', fake.get), CLOCK-120)
    assert not fake.calls


def test_once_expired_while_waiting_for_confirmation(tmp_path):
    fake = Discord()
    config = s.reminder_config(BASE | {'repeat': 'once', 'run_at': '2026-11-24T12:00:00+09:00'}, Targets('123', fake.get), CLOCK-120)
    store = s.ScheduleStore(tmp_path/'outbox.db')
    try:
        row = store.prepare_schedule('one', '123', '321', config, CLOCK-120)
        with pytest.raises(ValueError, match='already_passed'):
            store.activate(row['id'], '123', '321', 'test', CLOCK+1)
        assert s.next_run(config, CLOCK-1) == '2026-11-24T12:00:00+09:00'
        assert s.next_run(config, CLOCK+1) is None
    finally:
        store.close()


def test_ordinary_member_cannot_schedule(tmp_path, monkeypatch):
    fake = Discord()
    fake.members['123']['roles'] = []
    monkeypatch.setattr(s.time, 'time', lambda: CLOCK-120)
    with pytest.raises(PermissionError):
        s.invoke({'op': 'prepare_schedule', 'request_id': 'one',
                  'data': BASE | {'repeat': 'daily', 'hour': 12, 'minute': 0}},
                 context=CONTEXT, get=fake.get, path=tmp_path/'outbox.db')
    assert not fake.calls


@pytest.mark.parametrize('uncertain', [False, True])
def test_cancel_or_unknown_reminder_never_reposts(tmp_path, uncertain):
    fake, engine, workspace = Discord(), Engine(), Workspace()
    config = s.reminder_config(BASE | {'repeat': 'once', 'run_at': '2026-11-24T12:00:00+09:00'}, Targets('123', fake.get), CLOCK-120)
    store = s.ScheduleStore(tmp_path/'outbox.db')
    try:
        row = store.prepare_schedule('one', '123', '321', config, CLOCK-120)
        store.activate(row['id'], '123', '321', 'test', CLOCK-120)
        if uncertain:
            fake.fail_post = True
            assert 'error' in s.dispatch(store, workspace, engine, get=fake.get, write=fake.write, clock=CLOCK)[0]
        else:
            store.cancel(row['id'], '123')
        assert not s.dispatch(store, workspace, engine, get=fake.get, write=fake.write, clock=CLOCK+301)
        assert len(fake.calls) == int(uncertain)
    finally:
        store.close()
