"""Speaking first: silence by default, limits and reactions in code. Fake REST and model, real SQLite."""
from datetime import datetime
import json
from urllib.error import HTTPError
from types import SimpleNamespace as NS

import pytest

from oijwef098234.gujeuk_ai import access, notion_snapshot, proactive as p, schedules as s
from oijwef098234.gujeuk_ai.meeting import MeetingStore
from oijwef098234.gujeuk_ai.messaging import Targets
from test_discord_schedules import Engine, QUOTE, Rest, URL, Workspace

START = datetime.fromisoformat('2026-11-24T10:10:00+09:00').timestamp()  # Tuesday
SAID = {'speak': True, 'importance': 5, 'headline': '방문 준비가 비어 있어요', 'why': '내일 방문인데 자료 얘기가 없어요',
        'next': '10분만 모여 자료를 정해요', 'url': URL, 'quote': QUOTE}


class World(Rest):
    def __init__(self):
        super().__init__()
        self.text, self.pressed, self.opened, self.outage = QUOTE, {}, '123', None

    def get(self, path):
        if path == '/channels/456/messages?limit=50':
            return [{'id': '987', 'channel_id': '456', 'content': self.text},
                    {'id': '988', 'channel_id': '456', 'content': p.MARK + '**전에 한 말**', 'author': {'bot': True}}]
        if '/reactions/' in path:
            if self.outage:
                try:
                    raise HTTPError('', self.outage, '', {}, None)
                except HTTPError:
                    raise access.AccessDenied('hidden') from None
            return [{'id': '999', 'bot': True}] + [{'id': u} for u in self.pressed.get(path.split('/reactions/')[1], [])]
        return super().get(path)

    def write(self, method, path, payload=None):
        if path == '/users/@me/channels':
            return {'id': '700', 'type': 1, 'recipients': [{'id': self.opened}]}
        return super().write(method, path, payload)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(p, 'PAUSE', 0)
    fake, engine, store = World(), Engine(), s.ScheduleStore(tmp_path / 'outbox.db')
    engine.result = dict(SAID)
    workspace = Workspace()
    def enable(name='one', **data):
        settings = p.config({'mode': 'proactive', **(data or {'channel_id': '456'})}, Targets('123', fake.get))
        row = store.prepare_schedule(name, '123', '321', settings, START - 600)
        store.activate(row['id'], '123', '321', 'test', START - 600)
        return row['id']
    def run(hours=0, **kw):
        clock = START + hours * 3600
        return s.dispatch(store, workspace, engine, get=fake.get, write=fake.write, clock=clock, **kw)
    yield NS(fake=fake, engine=engine, store=store, workspace=workspace, enable=enable, run=run)
    store.close()


def posts(fake):
    return [c for c in fake.calls if c[0] == 'POST']


def test_only_weekday_daytime():
    at = lambda text: datetime.fromisoformat(text + '+09:00').timestamp()
    assert p.slot(at('2026-11-24T13:00:00')) == at('2026-11-24T12:10:00')
    assert p.slot(at('2026-11-23T09:00:00')) == p.slot(at('2026-11-22T12:10:00')) == at('2026-11-20T18:10:00')
    assert p.next_slot(at('2026-11-20T18:10:00')) == at('2026-11-23T10:10:00')


def test_speaks_once_with_evidence_then_limits_and_never_repeats(world):
    world.enable()
    assert world.run()[0]['state'] == 'sent' and world.run() == []
    sent = posts(world.fake)[0][2]
    assert sent['content'].startswith('💡 **방문 준비') and URL in sent['content'] and sent['allowed_mentions']['parse'] == []
    assert '전에 한 말' not in world.engine.prompts[0]
    assert world.run(2)[0]['reason'] == 'said_enough' and len(world.engine.prompts) == 1
    world.fake.text = QUOTE + ' 새 소식'
    assert world.run(4)[0]['reason'] == 'already_said'
    world.engine.result = SAID | {'headline': '다른 이야기', 'quote': '변경사항을 공유해요. 새 소식'}
    world.fake.text += ' 하나 더'
    assert world.run(6)[0]['reason'] == 'already_said'  # Same page again within two days.
    assert len(posts(world.fake)) == 1


def test_daily_limit(world, monkeypatch):
    monkeypatch.setattr(p, 'GAP', 0)
    world.enable()
    for n in range(3):
        world.fake.text = f'{QUOTE} {n}번째 새로운 소식이에요'
        world.engine.result = SAID | {'headline': f'{n}번 이야기', 'quote': f'{n}번째 새로운 소식이에요'}
        if n == 1:  # A different source, so only the daily limit can stop the third one.
            world.workspace.search_documents = lambda q, kind, limit: [
                {'url': f'https://github.com/x/{n}', 'title': 'PR', 'content': world.fake.text, 'kind': kind}]
        if n:
            world.engine.result['url'] = f'https://github.com/x/{n}'
        result = world.run(n * 2)[0]
        assert result.get('state') == ('sent' if n < 2 else 'quiet'), result
    assert result['reason'] == 'said_enough'


def test_quiet_when_nothing_matters_and_no_model_call_without_news(world):
    ident = world.enable()
    world.engine.result = {'speak': False}
    assert world.run()[0]['reason'] == 'nothing_important'
    assert world.run(2)[0]['reason'] == 'nothing_new' and len(world.engine.prompts) == 1
    world.fake.text += ' 새 소식'
    world.engine.result = SAID | {'importance': 3}
    assert world.run(4)[0]['reason'] == 'nothing_important'
    assert not posts(world.fake) and world.store.run_state(ident, START) == 'quiet'


@pytest.mark.parametrize('bad', [{'quote': '원문에 없는 인용이에요'}, {'why': '@everyone 보세요'}, {'url': 'https://example.com'},
                                 {'next': '가' * 151}, {'headline': 'http://x.y'}])
def test_ungrounded_or_unsafe_text_is_never_sent(world, bad):
    world.enable()
    world.engine.result = SAID | bad
    assert 'error' in world.run()[0] and not posts(world.fake)


def test_bell_counts_from_when_it_was_pressed_and_survives_outages(world):
    ident = world.enable()
    world.run()
    world.fake.members['77'] = {'user': {'id': '77'}, 'roles': []}
    bell = p.quoted(p.STOP, safe='') + '?limit=100'
    world.fake.pressed[bell] = ['77']
    assert world.run(24 * 6)[0]['reason'] == 'hushed_by_reaction'  # Pressed late, still three quiet days.
    world.fake.outage = 503
    assert 'error' in world.run(24 * 6 + 2)[0] and len(posts(world.fake)) == 1
    world.fake.outage = 404  # The message was deleted.
    world.engine.result = {'speak': False}
    assert world.run(24 * 6 + 4)[0]['reason'] == 'nothing_important'
    world.fake.outage, world.fake.pressed[bell] = None, ['123']
    assert world.run(24 * 6 + 6, dry_run=True)[0]['reason'] == 'stopped_by_reaction'
    assert world.store.owned(ident, '123')['state'] == 'active'  # A preview changes nothing.
    assert world.run(24 * 6 + 6)[0]['reason'] == 'stopped_by_reaction'
    settings = json.loads(world.store.owned(ident, '123')['config'])
    again = world.store.prepare_schedule('again', '123', '321', settings, START + 86400 * 6 + 7 * 3600)
    world.store.activate(again['id'], '123', '321', 'test', START + 86400 * 6 + 7 * 3600)
    assert world.run(24 * 7)[0]['reason'] == 'nothing_important'  # The old bell does not stop the new approval.


def test_unchanged_plan_is_reconsidered_the_next_day_and_own_words_are_no_evidence(world, monkeypatch):
    world.enable()
    world.engine.result = {'speak': False}
    world.run()
    assert world.run(24)[0]['reason'] == 'nothing_important' and len(world.engine.prompts) == 2
    monkeypatch.setattr(notion_snapshot, 'private_delivery', lambda *_: None)
    world.workspace.search_documents = lambda q, kind, limit: [
        {'url': f'https://discord.com/channels/{access.GUILD_ID}/456/5', 'title': 'x', 'kind': 'discord',
         'content': p.MARK + '**내가 한 말**'}] if kind == 'discord' else []
    settings = p.config({'mode': 'proactive', 'channel_id': '456'}, Targets('123', world.fake.get))
    assert '내가 한 말' not in str(p.gather(settings, '123', world.workspace, world.fake.get, s.evidence, True))


def test_bell_from_pm_stops_and_from_member_hushes(world):
    ident = world.enable()
    world.run()
    world.fake.members['77'] = {'user': {'id': '77'}, 'roles': []}
    bell = p.quoted(p.STOP, safe='') + '?limit=100'
    world.fake.pressed[bell] = ['77']
    assert world.run(24)[0]['reason'] == 'hushed_by_reaction'
    world.fake.text += ' 새 소식'
    world.engine.result = {'speak': False}
    assert world.run(24 * 6)[0]['reason'] == 'nothing_important'  # Next Monday: speaking is allowed again.
    world.fake.pressed[bell] = ['77', '123']
    assert world.run(24 * 7)[0]['reason'] == 'stopped_by_reaction'
    assert world.store.owned(ident, '123')['state'] == 'paused' and world.run(24 * 8) == []


def test_direct_message_reaches_only_the_approving_pm(world):
    world.enable(dm=True)
    world.workspace.search_documents = lambda q, kind, limit: [
        {'url': 'https://notion.so/a', 'title': '일정', 'content': QUOTE, 'kind': kind}] if kind == 'notion' else []
    world.engine.result = SAID | {'url': 'https://notion.so/a'}
    world.fake.opened = '555'
    assert world.run()[0]['error'] == 'AccessDenied' and not posts(world.fake)
    world.fake.opened = '123'
    result = world.run(2)[0]
    assert result['url'] == 'https://discord.com/channels/@me/700/777'
    assert posts(world.fake)[0][1] == '/channels/700/messages'


def test_long_pages_do_not_push_out_minutes(world, monkeypatch):
    monkeypatch.setattr(p, 'minutes', lambda _: [{'url': 'meeting:1', 'title': '회의록', 'content': '정한 일'}])
    monkeypatch.setattr(p, 'filter_evidence', lambda result, *_, **__: result)
    world.workspace.search_documents = lambda q, kind, limit: [
        {'url': f'https://{"discord.com" if kind == "discord" else kind + ".com"}/{n}', 'title': 't', 'content': '가' * 9000, 'kind': kind} for n in range(12)]
    urls = [d['url'] for d in p.gather(p.config({'mode': 'proactive', 'dm': True}, None), '123', world.workspace, world.fake.get, None, True)]
    assert urls[0] == 'meeting:1'
    assert [sum(site in u for u in urls) for site in ('discord.com', 'github.com', 'notion.com')] == [5, 4, 4]


def test_private_quotes_are_not_shown_to_the_model_for_an_open_channel():
    past = [{'said': {'headline': '급여 조정', 'quote': '비공개 인용', 'private': True}},
            {'said': {'headline': '공개 소식', 'quote': '공개 인용', 'private': False}}]
    text = p.prompt({'content': ''}, [], past, False, START)
    assert '비공개 인용' not in text and '급여' not in text and '공개 소식' in text
    assert '비공개 인용' in p.prompt({'content': ''}, [], past, True, START)


def test_private_material_is_not_posted_after_the_channel_opened_up(world, monkeypatch):
    opened = []
    def check(*_):
        if opened:
            raise access.AccessDenied('now public')
    monkeypatch.setattr(notion_snapshot, 'private_delivery', check)
    world.enable()
    world.engine.hook = lambda: opened.append(1)
    assert world.run()[0]['error'] == 'AccessDenied' and not posts(world.fake)


def test_bell_on_an_unconfirmed_message_still_counts(world):
    world.enable()
    world.fake.fail_readback = True
    assert 'error' in world.run()[0] and len(posts(world.fake)) == 1
    world.fake.fail_readback = False
    world.fake.pressed[p.quoted(p.STOP, safe='') + '?limit=100'] = ['123']
    assert world.run(24)[0]['reason'] == 'stopped_by_reaction'


def test_only_own_dm_or_one_channel_can_be_configured(world):
    targets = Targets('123', world.fake.get)
    for bad in ({'dm': True, 'channel_id': '456'}, {}, {'dm': '123'}, {'channel_id': '456', 'user': '9'},
                {'channel_id': '456', 'content': '가' * 201}):
        with pytest.raises(ValueError):
            p.config({'mode': 'proactive', **bad}, targets)


def test_private_sources_only_for_pm_audience(world, tmp_path, monkeypatch):
    meetings = MeetingStore(tmp_path / 'meetings')
    ident = meetings.create('기관 미팅', 'offline')
    meetings.finish(ident, {'title': '', 'summary': ['비공개 논의'], 'speakers': [], 'utterances': 1, 'untranscribed': 0, 'dropped': 0,
                            **{k: [] for k in ('decisions', 'actions', 'proposals', 'questions', 'agency_requests')}})
    meetings.close()
    world.workspace.path = tmp_path / 'workspace.db'
    world.workspace.search_documents = lambda q, kind, limit: [
        {'url': 'https://notion.so/pm', 'title': 'PM', 'content': '급여 자료예요', 'kind': kind, 'visibility': 'pm_only'}] if kind == 'notion' else []
    settings = p.config({'mode': 'proactive', 'channel_id': '456'}, Targets('123', world.fake.get))
    def read():
        private = p.is_private(settings, '123', world.fake.get)
        return json.dumps(p.gather(settings, '123', world.workspace, world.fake.get, s.evidence, private), ensure_ascii=False)
    assert '급여' not in read() and '비공개 논의' not in read() and QUOTE in read()
    monkeypatch.setattr(notion_snapshot, 'private_delivery', lambda *_: None)
    assert '급여' in read() and '비공개 논의' in read()


def test_lost_role_and_one_target_per_run(world):
    world.enable()
    world.enable('two', dm=True)
    assert len(world.run()) == 1 and len(world.run()) == 1  # The second waits for the next minute.
    world.fake.members['123']['roles'] = []
    assert world.run(24)[0]['error'] == 'AccessDenied'


def test_enabling_needs_the_typed_confirmation(world, tmp_path):
    context = {'platform': 'discord', 'scope_id': access.GUILD_ID, 'actor_id': '123', 'chat_id': '321', 'thread_id': '', 'message_id': '789'}
    def call(op, data):
        return s.invoke({'op': op, 'request_id': 'r1', 'data': data}, context=context, get=world.fake.get, path=tmp_path / 'outbox.db')['result']
    ready = call('prepare_schedule', {'mode': 'proactive', 'dm': True})
    assert '본인의 개인 메시지' in ready['instruction']
    world.fake.confirm = '응 켜줘'
    with pytest.raises(access.AccessDenied):
        call('activate_schedule', {'schedule_id': ready['schedule_id']})
    world.fake.confirm = ready['confirmation']
    assert call('activate_schedule', {'schedule_id': ready['schedule_id']})['schedules'][0]['next_run']
