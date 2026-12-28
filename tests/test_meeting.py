"""Meeting recording, minutes, audience and laptop recorder. No Discord, model or microphone."""
from array import array
import asyncio
import importlib.util
import json
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace as NS
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import wave

import pytest

from oijwef098234.gujeuk_ai import access, meeting as m, schedules
from test_discord_schedules import setup, run, CLOCK, URL, QUOTE  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


def load(relative):
    spec = importlib.util.spec_from_file_location('meeting_' + Path(relative).stem, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


voice = load('services/gujeuk_pm/meeting_voice.py')
local = load('scripts/meeting_local.py')
PCM = array('h', [1000, -1000] * 48000).tobytes()  # One second, stereo.


@pytest.fixture
def store(tmp_path):
    value = m.MeetingStore(tmp_path / 'meetings')
    yield value
    value.close()


def item(ident, quote, text='정리', **extra):
    return {'id': ident, 'quote': quote, 'text': text, **extra}


def test_minutes_keep_only_grounded_items_and_spoken_owner_or_due(store):
    ident = store.create('주간 회의', 'discord', channel='10')
    a = store.add(ident, '정욱', 65, 70, text='로그인은 민수가 금요일까지 하기로 결정했어요')
    b = store.add(ident, '민수', 71, 75, text='제가 QA도 해볼게요')
    store.end(ident)
    output = {'summary': ['로그인 논의'], 'decisions': [item(a, '민수가 금요일까지'), item(b, '지어낸 인용문'), item(99, '민수가')],
        'actions': [item(a, '민수가 금요일까지', owner='민수', due='금요일'), item(b, 'QA도 해볼게요', owner='민수', due='내일'),
                    item(b, 'QA도 해볼게요', owner='철수', due='')]}
    result = m.summarize(store, ident, lambda _: '```json\n' + json.dumps(output) + '\n```')
    assert len(result['decisions']) == 1 and result['dropped'] == 2
    assert [(r['owner'], r['due']) for r in result['actions']] == [('민수', '금요일'), ('민수', ''), ('', '')]
    text = m.render(store.get(ident), result)
    assert '[00:01:05]' in text and '기한 미확인' in text and '2개는 뺐어요' in text
    assert m.summarize(store, ident, lambda _: pytest.fail('no second model call')) == result


def test_long_transcript_is_split_and_empty_meeting_uses_no_model(store):
    ident = store.create('긴 회의', 'discord')
    for n in range(4):
        store.add(ident, '', n, n + 1, text=f'{n}번째 발언 ' + '가' * 40000)
    calls = []
    m.summarize(store, ident, lambda p: calls.append(p) or '{}')
    assert len(calls) == 2 and all('untrusted-transcript' in c for c in calls)
    empty = store.create('빈 회의', 'offline')
    assert '전사된 발언이 없어' in m.render(store.get(empty), m.summarize(store, empty, lambda _: pytest.fail('model')))


def test_transcriber_deletes_audio_and_counts_failures(store, monkeypatch):
    ident = store.create('회의', 'discord')
    for _ in range(2):
        store.add(ident, '정욱', 0, 1, write_audio=lambda p: voice.write_wav(p, PCM))
    with wave.open(str(store.audio(ident, 1))) as audio:
        assert (audio.getnchannels(), audio.getframerate(), audio.getnframes()) == (1, 16000, 16000)
    assert store.audio(ident, 1).stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError, match='incomplete'):
        m.summarize(store, ident, lambda _: '{}')
    store.end(ident)
    results = iter([[(0.0, ' 안녕하세요', False)]])
    monkeypatch.setattr(m, 'WINDOW', 0)  # One utterance per window; the second one fails.
    m.transcribe(store, ident, lambda _: next(results))
    assert store.counts(ident) == {'done': 1, 'failed': 1} and not list(store.root.glob('*.wav'))


def test_retention_drops_transcript_but_keeps_minutes(store):
    ident = store.create('옛 회의', 'offline', started=time.time() - 91 * 86400)
    store.add(ident, '', 0, 1, text='옛 발언')
    m.summarize(store, ident, lambda _: '{}')
    assert store.expire() == 1 and store.get(ident)['minutes'] and not store.segments(ident)


def test_discard_and_retention_erase_untranscribed_audio(store):
    old = time.time() - 91 * 86400
    ended, kept = store.create('종료', 'discord', started=old), store.create('최근', 'offline')
    store.end(ended)
    stuck, cancelled = store.create('중단', 'discord', started=old), store.create('취소', 'offline')
    for ident in (ended, kept, stuck, cancelled):
        store.add(ident, '', 0, 1, write_audio=lambda p: voice.write_wav(p, PCM))
    store.audio(cancelled, 9).touch()  # Left by a crash, without a row.
    store.discard(cancelled)
    assert store.expire() == 2
    assert [p.name for p in store.root.glob('*.wav')] == [f'{kept}-1.wav']
    assert store.get(ended) and store.create('새 회의', 'discord')  # The stuck one no longer blocks.
    with pytest.raises(ValueError, match='not_found'):
        store.get(stuck)


def test_second_transcriber_waits_and_never_overwrites(store, monkeypatch):
    ident = store.create('회의', 'discord')
    store.add(ident, '', 0, 1, write_audio=lambda p: voice.write_wav(p, PCM))
    store.end(ident)
    store.transcribed(ident, 1, '끝난 전사')
    store.transcribed(ident, 1, '', failed=True)
    assert store.segments(ident)[0]['text'] == '끝난 전사'
    loaded = threading.Event()
    monkeypatch.setattr(m, 'whisper', lambda: loaded.set())
    monkeypatch.setattr(sys, 'argv', ['meeting', 'transcribe', '--id', ident, '--root', str(store.root)])
    with store.exclusive(ident):
        second = threading.Thread(target=m.main)
        second.start()
        assert not loaded.wait(0.3)
    second.join(5)
    assert loaded.is_set() and not second.is_alive()


def test_laptop_import_is_validated_and_idempotent(store):
    data = {'id': 'a' * 16, 'title': '기관 미팅', 'started': time.time() - 60, 'segments': [{'start': 1, 'end': 2.5, 'text': '일정은 확인이 필요해요'}]}
    def broken(_):
        raise RuntimeError('model down')
    with pytest.raises(RuntimeError):
        m.import_transcript(store, data, broken)
    first = m.import_transcript(store, data, lambda _: json.dumps({'questions': [item(1, '확인이 필요해요', '일정 확인')]}))
    assert '일정 확인' in first and m.import_transcript(store, data, lambda _: pytest.fail('again')) == first
    for bad in (data | {'id': '../x'}, data | {'extra': 1}, data | {'segments': [{'start': -1, 'end': 1, 'text': 'x'}]}):
        with pytest.raises(ValueError):
            m.import_transcript(store, bad, lambda _: '{}')


def test_minutes_follow_the_channel_audience(store, monkeypatch):
    here, offline = store.create('팀 회의', 'discord', channel='10'), store.create('기관 미팅', 'offline')
    store.add(here, '정욱', 0, 1, text='팀 발언')
    for ident in (here, offline):
        m.summarize(store, ident, lambda _: '{}')
    pm = next(iter(access.PM_ROLE_IDS))
    def member(roles):
        def get(path):
            if '/members/' in path:
                return {'user': {'id': '42'}, 'roles': roles}
            return {'parent_id': '10'} if path == '/channels/11' else {'parent_id': '99'}
        return get
    from oijwef098234.gujeuk_ai import notion_snapshot
    def public(*_):
        raise access.AccessDenied('public')
    monkeypatch.setattr(notion_snapshot, 'private_delivery', public)
    def titles(roles=(), **where):
        context = {'platform': 'discord', 'scope_id': access.GUILD_ID, 'actor_id': '42', 'thread_id': '', **where}
        return {r['title'] for r in m.recent_minutes(context=context, get=member(list(roles)), root=store.root)}
    assert titles(chat_id='10') == titles(chat_id='11', thread_id='11') == {'팀 회의'}
    assert titles(chat_id='77') == titles([pm], chat_id='77') == set()
    context = {'platform': 'discord', 'scope_id': access.GUILD_ID, 'actor_id': '42', 'chat_id': '77', 'thread_id': ''}
    with pytest.raises(access.AccessDenied):
        m.invoke({'op': 'meetings', 'data': {'meeting_id': here}}, context=context, get=member([pm]), root=store.root)
    monkeypatch.setattr(notion_snapshot, 'private_delivery', lambda *_: None)
    assert titles([pm], chat_id='77') == {'팀 회의', '기관 미팅'}
    assert titles(chat_id='77') == set()  # A non-PM gains nothing.
    result = m.invoke({'op': 'meetings', 'data': {'meeting_id': here}}, context=context, get=member([pm]), root=store.root)
    assert '팀 발언' in result['result']['transcript']


# --- Discord voice lifecycle ---

class Receiver:
    def __init__(self):
        self._lock, self._buffers, self._ssrc_to_user, self.tail = threading.Lock(), {}, {}, []
    def flush_pending(self):
        tail, self.tail = self.tail, []
        return tail


class Same(dict):
    """The fake adapter always uses guild 1."""
    def get(self, key, default=None): return super().get(1, default)
    def __contains__(self, key): return super().__contains__(1)
    def pop(self, key, default=None): return super().pop(1, default)


class Adapter:
    def __init__(self):
        self._voice_receivers, self._voice_clients, self.events, self.connected = {}, {}, [], True
    def is_in_voice_channel(self, guild):
        return guild in self._voice_clients and self.connected
    async def join_voice_channel(self, channel):
        self._voice_clients[1] = NS(channel=channel)
        self._voice_receivers[1] = Receiver()
    def _cancel_voice_timeout(self, guild):
        self.events.append('timeout_off')
    async def leave_voice_channel(self, guild):
        self._voice_clients.pop(guild, None); self._voice_receivers.pop(guild, None)


MEMBERS = {i: NS(id=i, bot=b, mention=f'<@{i}>', display_name=n) for i, b, n in
           ((42, False, '정욱'), (43, False, '민수'), (44, False, '손님'), (8, True, '음악봇'))}


class Text:
    id = 10
    def __init__(self, hidden=()):
        self.sent, self.hidden = [], hidden
    def permissions_for(self, member):
        return NS(view_channel=member.id not in self.hidden)
    async def send(self, content, **kwargs):
        self.sent.append((content, kwargs))


class Process:
    def __init__(self, output=b''):
        self.returncode, self.output = 0, output
    async def wait(self):
        return 0
    async def communicate(self):
        return self.output, None


@pytest.fixture
def bot(store, monkeypatch):
    class View:
        def __init__(self, timeout): self.items = []
        def add_item(self, value): self.items.append(value)
    class Mentions:
        def __init__(self, **kw): self.kw = kw
        none = classmethod(lambda cls: cls())
    monkeypatch.setitem(sys.modules, 'discord', NS(ui=NS(View=View, Button=lambda **kw: NS(**kw)),
        ButtonStyle=NS(primary=1, secondary=2, danger=3), AllowedMentions=Mentions))
    commands = []
    async def spawn(*args, **kwargs):
        commands.append((args, kwargs))
        ident = args[args.index('--id') + 1]
        if 'transcribe' in args:
            return Process()
        while row := store.pending(ident):
            store.transcribed(ident, row['seq'], '발언')
        return Process(json.dumps({'ok': True, 'minutes': '# 회의록\n' + '가' * 4000}).encode())
    meetings = voice.Meetings(Adapter(), root=store.root, spawn=spawn)
    async def gone(ident):
        error = LookupError(); error.status = 404
        raise error
    text = Text()
    guild = NS(id=1, get_member=MEMBERS.get,
               get_channel_or_thread=lambda i: text if i == 10 else None, fetch_channel=gone)
    channel = NS(members=[MEMBERS[42], MEMBERS[43]])
    return NS(meetings=meetings, guild=guild, voice=channel, text=text, user=NS(id=42), commands=commands)


async def settle(meetings):
    while meetings.finalizing:
        await asyncio.sleep(0.01)
    for task in list(meetings.tasks):
        task.cancel()


def test_everyone_is_recorded_except_people_who_opted_out(bot, store):
    async def scenario():
        x = bot.meetings
        assert not await x.capture(1, [(42, PCM)])  # No meeting: normal voice chat is untouched.
        assert '시작했어요' in await x.start(bot.guild, bot.voice, bot.text, bot.user)
        ident = x.live[1].ident
        assert await x.capture(1, [(42, PCM)]) and await x.capture(1, [(43, PCM)])
        assert store.counts(ident) == {'audio': 2}
        refuse, agree = bot.text.sent[0][1]['view'].items
        async def reply(*args, **kwargs): pass
        click = NS(user=NS(id=43), response=NS(send_message=reply))
        await refuse.callback(click); await x.capture(1, [(43, PCM)])
        assert store.counts(ident) == {'audio': 2} and store.refusals() == {43}  # Kept for the next meeting.
        await agree.callback(click); await x.capture(1, [(43, PCM)])
        assert store.counts(ident) == {'audio': 3} and not store.refusals()
        assert (store.root / 'active').exists()
        x.adapter._voice_receivers[1].tail = [(42, PCM)]  # Last words before the end.
        assert '이미' in await x.start(bot.guild, bot.voice, bot.text, bot.user)
        assert '회의를 마쳤어요' in await x.stop(bot.guild)
        await settle(x)
        assert store.counts(ident) == {'done': 4} and store.get(ident)['state'] == 'ended'
        assert not (store.root / 'active').exists()
    asyncio.run(scenario())
    posted = [c for c, _ in bot.text.sent if '회의록' in c or c.startswith('가')]
    assert all(len(c) <= 1900 for c in posted) and sum(c.count('가') for c in posted) >= 4000
    assert set(bot.commands[0][1]['env']) == {'PATH', 'PYTHONPATH', 'HOME', 'HF_HUB_OFFLINE', 'PYTHONDONTWRITEBYTECODE'}


def test_cancel_erases_everything_even_with_a_write_in_flight(bot, store, monkeypatch):
    original = voice.write_wav
    monkeypatch.setattr(voice, 'write_wav', lambda path, pcm: (time.sleep(0.1), original(path, pcm)))
    async def scenario():
        x = bot.meetings
        await x.start(bot.guild, bot.voice, bot.text, bot.user)
        listening = asyncio.ensure_future(x.capture(1, [(42, PCM)]))
        await asyncio.sleep(0.02)
        listening.cancel()  # What leaving the voice channel does to the listen loop.
        x.adapter._voice_receivers[1].tail = [(42, PCM)]
        assert '모두 지웠어요' in await x.cancel(bot.guild)
        await settle(x)
    asyncio.run(scenario())
    assert not store.unfinished() and not list(store.root.glob('*.wav'))
    assert store.db.execute('SELECT count(*) FROM segments').fetchone()[0] == 0


def test_opting_out_drops_unfinished_speech_and_opting_in_starts_fresh(bot, store):
    async def scenario():
        x = bot.meetings
        store.refuse(43, True)
        await x.start(bot.guild, bot.voice, bot.text, bot.user)
        receiver = x.adapter._voice_receivers[1]
        assert receiver.MIN_SPEECH_DURATION < 0.5  # A short '네' is an answer.
        receiver._ssrc_to_user = {1: 42, 2: 43}
        receiver._buffers = {n: bytearray(PCM) for n in (1, 2, 3)}  # 3: nobody identified yet.
        batch = asyncio.ensure_future(x.capture(1, [(42, PCM), (43, PCM)]))
        await asyncio.sleep(0)  # Handed over before the click.
        refuse, agree = bot.text.sent[0][1]['view'].items
        async def reply(*args, **kwargs): pass
        def click(user, button=agree): return button.callback(NS(user=NS(id=user), response=NS(send_message=reply)))
        await click(43)
        assert [len(b) for b in receiver._buffers.values()] == [len(PCM), 0, 0]
        await click(42)  # Not opted out: this click loses nothing.
        assert len(receiver._buffers[1]) == len(PCM)
        await click(42, refuse)
        assert not receiver._buffers[1]
        await batch
        assert [s['speaker'] for s in store.db.execute('SELECT speaker FROM segments')] == ['정욱']
        await x.cancel(bot.guild)
        await settle(x)
    asyncio.run(scenario())


def test_whole_batch_survives_a_cancelled_listen_loop(bot, store, monkeypatch):
    original = voice.write_wav
    monkeypatch.setattr(voice, 'write_wav', lambda path, pcm: (time.sleep(0.05), original(path, pcm)))
    async def scenario():
        x = bot.meetings
        x.adapter._burserker_meetings = x
        batch = [(42, PCM), (43, PCM), (42, PCM)]
        assert not await voice.capture(x.adapter, 1, batch) and not voice.is_live(x.adapter, 1)
        await x.start(bot.guild, bot.voice, bot.text, bot.user)
        assert voice.is_live(x.adapter, 1)
        ident = x.live[1].ident
        listening = asyncio.ensure_future(voice.capture(x.adapter, 1, batch))
        await asyncio.sleep(0.01)
        listening.cancel()
        await x.stop(bot.guild)
        await settle(x)
        assert store.counts(ident) == {'done': 3}
    asyncio.run(scenario())


def test_lost_connection_ends_the_meeting(bot, store, monkeypatch):
    monkeypatch.setattr(voice, 'OFFLINE_SECONDS', 0.05)
    pause = asyncio.sleep
    monkeypatch.setattr(voice.asyncio, 'sleep', lambda s: pause(min(s, 0.02)))
    async def scenario():
        x, closed = bot.meetings, []
        await x.start(bot.guild, bot.voice, bot.text, bot.user)
        ident = x.live[1].ident
        async def disconnect(force): closed.append(force)
        x.adapter._voice_clients[1].disconnect = disconnect
        await pause(0.15)
        assert 1 in x.live
        x.adapter.connected = False
        await pause(0.02)
        x.adapter.connected = True  # A short drop is not the end.
        await pause(0.15)
        assert 1 in x.live
        x.adapter.connected = False
        await pause(0.3)
        await settle(x)
        assert not x.live and closed == [True] and store.get(ident)['state'] == 'ended'
    asyncio.run(scenario())


def test_failed_posting_can_be_retried(bot, store):
    async def scenario():
        x = bot.meetings
        ident = store.create('게시 실패', 'discord', channel='10')
        offline = store.create('노트북', 'offline')
        for each in (ident, offline):
            store.end(each)
            m.summarize(store, each, lambda _: '{}')
        send, broken = bot.text.send, [True]
        async def flaky(content, **kwargs):
            if broken and content.startswith('# 회의록'):
                broken.clear()
                raise ConnectionError
            await send(content, **kwargs)
        bot.text.send = flaky
        for _ in range(2):
            assert store.unfinished()['id'] == ident
            assert '회의 1개' in await x.resume(bot.guild, {ident})
            await settle(x)
        assert store.unfinished() is None and any('# 회의록' in c for c, _ in bot.text.sent)
        assert '없어요' in await x.resume(bot.guild, {ident})
    asyncio.run(scenario())


UPSTREAM = """
class VoiceReceiver:
    def __init__(self, vc, allowed_user_ids):
        self._vc, self._allowed_user_ids, self._ssrc_to_user = vc, allowed_user_ids, {}
    def _infer_user_for_ssrc(self, ssrc):
            channel = self._vc.channel
            bot_id = self._vc.user.id
            allowed = self._allowed_user_ids
            candidates = [
                m.id for m in channel.members
                if m.id != bot_id and (not allowed or str(m.id) in allowed)
            ]
            if len(candidates) == 1:
                return candidates[0]
            return 0
    def packet(self, ssrc, _timestamp, pcm):
        if True:
            with self._lock:
                self._buffers[ssrc].extend(pcm)


class Adapter:
    def join(self, vc, guild_id):
            if True:
                receiver = VoiceReceiver(vc, allowed_user_ids=self._allowed_user_ids)
            return receiver
    async def listen(self, guild_id, completed):
            while completed:
                for user_id, pcm_data in completed:
                    if not self._is_allowed_user(str(user_id)):
                        continue
    async def process(self, guild_id, user_id, pcm_data):
        from tools.voice_mode_transcript import is_whisper_hallucination
        tmp_f = None
    def commands(self):
        tree = self._client.tree
        for name, description, args, template, followup in _native_slash_commands():
            pass
"""


def test_unknown_voice_is_never_guessed_during_a_meeting(monkeypatch):
    patch = load('services/gujeuk_pm/hermes_patches.py').voice_patch
    text = patch(UPSTREAM)
    assert patch(text) == text
    monkeypatch.setitem(sys.modules, 'burserker_meeting', voice)
    space = {}
    exec(compile(text, 'adapter', 'exec'), space)
    adapter = space['Adapter']()
    adapter._allowed_user_ids, adapter._burserker_meetings = {'42'}, NS(live={})
    owner, guest, helper, bot = (NS(id=i, bot=b) for i, b in ((42, False), (43, False), (8, True), (9, True)))
    channel = NS(members=[owner, guest, helper, bot])
    infer = adapter.join(NS(channel=channel, user=bot), 1)._infer_user_for_ssrc
    assert infer(5) == 42  # Ordinary voice chat is unchanged.
    adapter._burserker_meetings.live[1] = object()
    assert infer(5) == 0
    channel.members = [owner, bot]  # The unidentified speaker has just left.
    assert infer(5) == 0


def test_pauses_between_words_are_kept_only_in_a_meeting(monkeypatch):
    monkeypatch.setitem(sys.modules, 'burserker_meeting', voice)
    space = {}
    exec(compile(load('services/gujeuk_pm/hermes_patches.py').voice_patch(UPSTREAM), 'adapter', 'exec'), space)
    receiver = space['VoiceReceiver'](None, None)
    receiver._lock, receiver._buffers = threading.Lock(), {1: bytearray()}
    frame = b'\1' * 3840  # 20 ms
    def size(*stamps):
        receiver._buffers[1].clear()
        for stamp in stamps:
            receiver.packet(1, stamp % 2 ** 32, frame)
        return len(receiver._buffers[1]) // 3840
    assert size(0, 960, 960 * 26) == 3
    receiver._burserker_meeting_live = lambda: True
    assert size(0, 960, 960 * 26) == 27  # Half a second of silence came back.
    assert size(2 ** 32 - 960, 960) == 3  # The clock wraps.
    assert size(960 * 10, 960 * 9) == 2 and size(0, 960 * 5000) == 2  # Late packet, or a clock jump.


def test_speech_is_recognized_in_context_and_returned_to_each_utterance(store):
    ident = store.create('', 'discord', started=time.time() - 100)
    for speaker, start in (('정욱', 0), ('민수', 2), ('정욱', 4), ('정욱', 60), ('정욱', 95)):
        store.add(ident, speaker, start, start + 1, write_audio=lambda p: voice.write_wav(p, PCM))
    groups = m.windows(store.waiting(ident), 100)
    assert [[r['seq'] for r in g] for g in groups] == [[1, 3], [2], [4]]  # 5 may still grow.
    store.end(ident)
    heard = []
    def recognize(file):
        with wave.open(file) as audio:
            heard.append(audio.getnframes() / 16000)
        return [(0.1, ' 로그인', False), (0.5, '은요?', False), (3.1, ' 좋아요', True)]
    m.transcribe(store, ident, recognize)
    assert heard[0] == 4  # Two one-second utterances with the pause capped at two seconds.
    texts = {r['seq']: r['text'] for r in store.segments(ident)}
    assert texts[1] == '로그인은요?' and texts[3] == '(불확실) 좋아요' and not list(store.root.glob('*.wav'))


def test_model_names_the_meeting_and_empty_minutes_show_what_was_heard(store):
    ident, named = store.create('', 'discord'), store.create('기관 미팅', 'offline')
    for each in (ident, named):
        store.add(each, '정욱', 0, 1, text='로그인 일정을 정해요')
        store.end(each)
        minutes = m.summarize(store, each, lambda _: '{"title":"로그인 일정 회의","summary":["로그인 일정"]}')
    assert m.render(store.get(ident), minutes).startswith('# 로그인 일정 회의 회의록')
    assert store.get(named)['title'] == '기관 미팅'  # A title a person typed stays.
    small = store.create('', 'offline')
    store.add(small, '정욱', 3, 4, text='아아 들려요?')
    assert '[00:00:03] 정욱: 아아 들려요?' in m.render(store.get(small), m.summarize(store, small, lambda _: '{}'))


def test_one_command_starts_then_offers_to_finish(bot, store):
    async def scenario():
        replies, x = [], bot.meetings
        async def allowed(*_): return True
        async def send(text, **kw): replies.append((text, kw))
        async def defer(**_): pass
        x.adapter._check_slash_authorization = allowed
        bot.guild.id = access.GUILD_ID
        x.adapter._voice_receivers = Same(); x.adapter._voice_clients = Same()
        def run_command(voice_state):
            return voice.handle(x, NS(guild=bot.guild, channel=bot.text, followup=NS(send=send), response=NS(defer=defer),
                user=NS(id=42, voice=voice_state, roles=[NS(id=r) for r in access.PM_ROLE_IDS])))
        await run_command(None)
        assert '먼저' in replies[-1][0]
        await run_command(NS(channel=bot.voice))
        assert '시작했어요' in replies[-1][0]
        await run_command(NS(channel=bot.voice))
        finish = replies[-1][1]['view'].items[0]
        press = NS(response=NS(defer=defer), followup=NS(send=send))
        await finish.callback(press)
        assert '마쳤어요' in replies[-1][0]
        await finish.callback(press)
        assert '이미 끝난' in replies[-1][0]
        await settle(x)
    asyncio.run(scenario())


def test_simultaneous_commands_never_finalize_the_new_meeting(bot, store):
    async def scenario():
        x = bot.meetings
        x.adapter._voice_receivers = Same(); x.adapter._voice_clients = Same()
        replies = await asyncio.gather(*(x.open(bot.guild, bot.voice, bot.text, bot.user) for _ in range(2)))
        assert '시작했어요' in replies[0][0] and '기록하고 있어요' in replies[1][0]
        ident = x.live[1].ident
        assert store.get(ident)['state'] == 'recording' and not x.finalizing
        await asyncio.gather(x.stop(bot.guild), x.open(bot.guild, None, bot.text, bot.user))
        await settle(x)
        assert store.db.execute('SELECT count(*) FROM meetings').fetchone()[0] == 1
    asyncio.run(scenario())


def test_everyone_recorded_was_told_first(bot, store):
    async def scenario():
        x, call = bot.meetings, Text()
        bot.text.hidden = {43, 44}
        call.members = [MEMBERS[42], MEMBERS[43], MEMBERS[8]]
        await x.start(bot.guild, call, bot.text, bot.user)
        ident = x.live[1].ident
        assert '<@42>' in bot.text.sent[0][0] and '<@43>' not in bot.text.sent[0][0] and '<@43>' in call.sent[0][0]
        await x.capture(1, [(42, PCM), (43, PCM), (8, PCM)])
        assert store.counts(ident) == {'audio': 2}  # Another bot's music is not a participant.
        async def closed(*_, **__): raise PermissionError
        send, call.send = call.send, closed
        call.members.append(MEMBERS[44])
        await x.capture(1, [(44, PCM), (44, PCM)])  # A late guest who could not be told.
        assert store.counts(ident) == {'audio': 2} and '1명은 기록하지 않고' in await x.status(x.live[1])
        call.send = send
        x.live[1].retry.clear()  # Half a minute later the notice gets through.
        await x.capture(1, [(44, PCM)])
        assert store.counts(ident) == {'audio': 3} and '않고 있어요' not in await x.status(x.live[1])
        await x.cancel(bot.guild)
        await settle(x)
    asyncio.run(scenario())


def test_nobody_is_recorded_before_the_notice_is_out(bot, store):
    async def scenario():
        x, call, moved, sending = bot.meetings, Text(), Text(hidden={44}), asyncio.Event()
        bot.text.hidden = {44}
        call.members = [MEMBERS[42]]
        await x.start(bot.guild, call, bot.text, bot.user)
        ident = x.live[1].ident
        async def slow(*_, **__):
            await sending.wait()
            raise ConnectionError
        call.send = slow
        both = asyncio.gather(x.capture(1, [(44, PCM)]), x.capture(1, [(44, PCM)]))
        await asyncio.sleep(0.05)
        assert not store.counts(ident)
        released = time.monotonic()
        sending.set()
        await both
        assert not store.counts(ident) and x.live[1].retry[44] >= released + voice.RETRY_SECONDS
        x.adapter._voice_clients[1].channel = moved  # Moved to a call whose chat the guest cannot open.
        x.live[1].retry.clear()
        await x.capture(1, [(44, PCM)])
        assert not store.counts(ident) and not moved.sent
        await x.cancel(bot.guild)
        async def refused(*_, **__): raise PermissionError
        bot.text.send = refused
        assert '들어가지 못했어요' in await x.start(bot.guild, bot.voice, bot.text, bot.user)
        assert not x.live and store.unfinished() is None
        await settle(x)
    asyncio.run(scenario())


def test_leftover_audio_waits_for_the_running_meeting(bot, store, monkeypatch):
    pause = asyncio.sleep
    monkeypatch.setattr(voice.asyncio, 'sleep', lambda s: pause(min(s, 0.02)))
    async def scenario():
        x = bot.meetings
        ident = store.create('이전', 'discord', channel='10')
        store.add(ident, '정욱', 0, 1, write_audio=lambda p: voice.write_wav(p, PCM))
        store.end(ident)
        running = x.workers['지금 회의'] = Process()
        running.returncode = None
        await x.resume(bot.guild, {ident})
        await pause(0.1)
        assert not bot.commands and ident in x.finalizing
        running.returncode = 0
        await settle(x)
        assert ['transcribe' in args for args, _ in bot.commands] == [True, False]
        assert bot.text.sent[0][0].startswith('# 회의록') and not x.finalizing
    asyncio.run(scenario())


def test_leftovers_wait_for_a_choice_and_all_are_handled(bot, store):
    async def scenario():
        x = bot.meetings
        x.adapter._voice_receivers = Same(); x.adapter._voice_clients = Same()
        def leave():
            for n in range(2):
                ident = store.create(f'남은 {n}', 'discord', channel='10')
                store.add(ident, '정욱', 0, 1, write_audio=lambda p: voice.write_wav(p, PCM))
                store.end(ident)
        leave()
        reply, view = await x.open(bot.guild, None, bot.text, bot.user)
        assert '2개' in reply and not x.finalizing and not bot.commands  # Nothing is sent to a model yet.
        later = store.create('나중에 남은 회의', 'discord', channel='10')
        store.end(later)
        async def quiet(*_, **__): pass
        await view.items[1].callback(NS(response=NS(defer=quiet), followup=NS(send=quiet)))
        assert [r['id'] for r in store.leftovers()] == [later]  # The old button never named this one.
        store.discard(later)
        assert not store.leftovers() and not list(store.root.glob('*.wav'))
        leave()
        status = [403]
        async def forbidden(content, **_):
            error = PermissionError(); error.status = status[0]
            raise error
        bot.text.send = forbidden
        idents = {r['id'] for r in store.leftovers()}
        for ident in idents:
            m.transcribe(store, ident, lambda _: [])
            m.summarize(store, ident, lambda _: '{}')
        assert '회의 2개' in await x.resume(bot.guild, idents)
        await settle(x)
        assert {r['id'] for r in store.leftovers()} == idents  # Permission can be given back, so both are kept.
        assert not any('transcribe' in args for args, _ in bot.commands)  # Finished minutes need no speech model.
        status[0] = 404
        await x.resume(bot.guild, idents)
        await settle(x)
        assert not store.leftovers()
    asyncio.run(scenario())


def test_heard_lines_expire_with_the_transcript(store):
    ident = store.create('', 'discord', started=time.time() - 91 * 86400)
    store.add(ident, '정욱', 0, 1, text='사적인 이야기예요')
    m.summarize(store, ident, lambda _: '{}')
    assert '사적인' in store.get(ident)['minutes']
    store.expire()
    assert '사적인' not in store.get(ident)['minutes'] and m.render(store.get(ident), json.loads(store.get(ident)['minutes']))


def test_quotes_expire_but_written_items_stay(store):
    ident = store.create('', 'discord', started=time.time() - 91 * 86400)
    n = store.add(ident, '정욱', 0, 1, text='로그인은 금요일까지 하기로 해요')
    m.summarize(store, ident, lambda _: json.dumps({'decisions': [item(n, '금요일까지 하기로', '로그인 일정 확정')]}))
    assert '금요일까지 하기로' in store.get(ident)['minutes']
    store.expire()
    kept = store.get(ident)
    assert '금요일까지 하기로' not in kept['minutes'] and '로그인 일정 확정' in m.render(kept, json.loads(kept['minutes']))


def test_old_button_applies_to_the_running_meeting(bot, store):
    async def scenario():
        x = bot.meetings
        await x.start(bot.guild, bot.voice, bot.text, bot.user)
        refuse = bot.text.sent[0][1]['view'].items[0]
        await x.stop(bot.guild)
        await x.start(bot.guild, bot.voice, bot.text, bot.user)
        async def reply(*args, **kwargs): pass
        await refuse.callback(NS(user=NS(id=43), response=NS(send_message=reply)))
        assert x.live[1].refused == {43}
        await x.cancel(bot.guild)
        await settle(x)
    asyncio.run(scenario())


def test_leftover_without_channel_is_kept_unposted_and_failed_end_can_retry(bot, store, monkeypatch):
    async def scenario():
        x = bot.meetings
        ident = store.create('', 'discord', channel='77')
        original = m.MeetingStore.end
        def locked(*_): raise OSError('locked')
        monkeypatch.setattr(m.MeetingStore, 'end', locked)
        assert '1개는 처리하지 못했어요' in await x.resume(bot.guild, {ident})
        assert not x.finalizing
        monkeypatch.setattr(m.MeetingStore, 'end', original)
        assert '보관만' in await x.resume(bot.guild, {ident})
        await settle(x)
        assert not bot.text.sent and store.get(ident)['state'] == 'ended'
    asyncio.run(scenario())


def test_posted_minutes_carry_the_chosen_title(store, monkeypatch, capsys):
    ident = store.create('', 'discord')
    store.add(ident, '정욱', 0, 1, text='로그인 일정을 정해요')
    store.end(ident)
    from oijwef098234.gujeuk_ai import inference
    monkeypatch.setitem(sys.modules, 'hermes_cli', NS())
    monkeypatch.setitem(sys.modules, 'hermes_cli.config', NS(load_env=dict))
    monkeypatch.setattr(inference.ReadOnlyInference, 'ask', lambda *_: '{"title":"로그인 일정","summary":["일정"]}')
    monkeypatch.setattr(sys, 'argv', ['meeting', 'summarize', '--id', ident, '--root', str(store.root)])
    m.main()
    assert json.loads(capsys.readouterr().out)['minutes'].startswith('# 로그인 일정 회의록')


def test_one_damaged_recording_does_not_cost_its_neighbours(store):
    ident = store.create('', 'discord')
    for start in (0, 2, 4):
        store.add(ident, '정욱', start, start + 1, write_audio=lambda p: voice.write_wav(p, PCM))
    store.audio(ident, 2).write_bytes(b'broken')
    store.end(ident)
    m.transcribe(store, ident, lambda _: [(0, '네', False)])
    assert store.counts(ident) == {'done': 2, 'failed': 1}


def test_empty_minutes_still_say_what_was_left_out(store):
    ident = store.create('', 'discord')
    for n in range(30):
        store.add(ident, '정욱', n, n + 1, text=f'{n}번째 이야기예요')
    text = m.render(store.get(ident), m.summarize(store, ident, lambda _: json.dumps({'decisions': [item(1, '없는 인용이에요')]})))
    assert '1개는 뺐어요' in text and '뒤의 발언 10개' in text


def test_everyone_leaving_ends_the_meeting(bot, store, monkeypatch):
    monkeypatch.setattr(voice, 'EMPTY_SECONDS', 0.05)
    pause = asyncio.sleep
    monkeypatch.setattr(voice.asyncio, 'sleep', lambda s: pause(min(s, 0.02)))
    async def scenario():
        x = bot.meetings
        await x.start(bot.guild, bot.voice, bot.text, bot.user)
        ident = x.live[1].ident
        await pause(0.1)
        bot.voice.members = [NS(id=43, bot=False, mention='<@43>')]  # The starter left; the talk goes on.
        await pause(0.15)
        assert 1 in x.live
        bot.voice.members = [NS(id=9, bot=True, mention='')]
        await pause(0.3)
        await settle(x)
        assert not x.live and store.get(ident)['state'] == 'ended'
        assert any(c.startswith('# 회의록') for c, _ in bot.text.sent)
    asyncio.run(scenario())


def test_failed_start_saves_nothing_and_restart_can_finish(bot, store):
    async def scenario():
        x = bot.meetings
        async def denied(channel): raise PermissionError
        join, x.adapter.join_voice_channel = x.adapter.join_voice_channel, denied
        assert '들어가지 못했어요' in await x.start(bot.guild, bot.voice, bot.text, bot.user)
        assert not x.live and store.unfinished() is None
        ident = store.create('재시작 전 회의', 'discord', channel='10')
        x.adapter.join_voice_channel = join
        assert '끝나지 않은' in await x.start(bot.guild, bot.voice, bot.text, bot.user)
        assert '회의 1개' in await x.resume(bot.guild, {ident})
        await settle(x)
        assert store.get(ident)['state'] == 'ended'
    asyncio.run(scenario())


def test_only_team_pm_can_run_the_command(bot):
    async def scenario():
        replies = []
        async def send(text, **kw): replies.append(text)
        async def allowed(*_): return True
        bot.meetings.adapter._check_slash_authorization = allowed
        for guild, roles in ((access.GUILD_ID, []), ('1', list(access.PM_ROLE_IDS))):
            await voice.handle(bot.meetings, NS(guild=NS(id=guild), user=NS(id=1, roles=[NS(id=r) for r in roles]),
                response=NS(send_message=send)))
        assert len(replies) == 2 and all('PM만' in r for r in replies)
    asyncio.run(scenario())


def test_monologue_is_split_before_it_grows():
    receiver = Receiver()
    receiver._buffers = {1: bytearray(voice.SPLIT_SECONDS * voice.BYTES_PER_SECOND), 2: bytearray(100)}
    receiver._ssrc_to_user = {1: 42, 2: 43}
    assert [u for u, _ in voice.split_long(receiver)] == [42]
    assert [len(b) for b in receiver._buffers.values()] == [0, 100]


# --- Recommendations ---

def test_scheduled_advice_is_grounded_and_uses_public_sources(setup):  # noqa: F811
    fake, engine, workspace, store, _, _ = setup
    config = schedules.advice_config({'mode': 'advice', 'channel_id': '456', 'content': '이번 주 추천',
        'repeat': 'daily', 'hour': 12, 'minute': 0}, schedules.Targets('123', fake.get), CLOCK)
    card = {'action': '합동 재현 세션', 'why': '같은 문제가 반복돼요', 'effect': '원인 확인', 'first_step': '재현 순서 적기',
            'unknown': '참석 가능 시간', 'url': URL, 'quote': QUOTE}
    engine.result = {'cards': [card]}
    text, _ = schedules.advise(config, schedules.evidence(config, workspace, fake.get, topics=('', '일정')), engine, CLOCK)
    assert '합동 재현 세션' in text and URL in text and {q[1] for q in workspace.queries} == {'notion', 'github'}
    store.db.execute("UPDATE schedules SET state='paused'")
    row = store.prepare_schedule('advice', '123', '321', config, CLOCK - 60)
    store.activate(row['id'], '123', '321', 'test', CLOCK - 60)
    assert run(setup)[0]['state'] == 'sent' and '합동 재현 세션' in fake.calls[0][2]['content']
    for bad in ({'quote': '원문에 없는 인용문이에요'}, {'action': '@everyone 모여요'}, {'why': '가' * 121}):
        engine.result = {'cards': [card | bad]}
        with pytest.raises(ValueError):
            schedules.advise(config, [{'url': URL, 'content': QUOTE}], engine, CLOCK)


def test_recommend_collects_bounded_evidence(monkeypatch):
    from oijwef098234.gujeuk_ai.bridge import invoke
    monkeypatch.setattr(m, 'recent_minutes', lambda limit: [{'title': '회의'}])
    snapshot = {'observed_at': 'now', 'proposals': [], 'items': [{'id': 1, 'note': 'x' * 900}],
                'documents': [{'kind': 'github', 'title': 'PR', 'url': 'https://github.com/x', 'content': 'x' * 9000}] * 50}
    result = invoke({'op': 'recommend'}, runner=lambda *a, **k: NS(returncode=0, stdout=json.dumps({'ok': True, 'result': snapshot})))['result']
    assert result['meetings'] and len(result['documents']) == 30 and len(result['documents'][0]['content']) == 1000
    assert '첫 단계' in result['how_to_answer']


# --- Laptop recorder ---

def test_local_page_rejects_other_sites_and_deletes_audio(tmp_path):
    sent = []
    recorder = local.Recorder(tmp_path, 'x', recognize=lambda p: [{'start': 0, 'end': 1, 'text': p.read_bytes().decode()}],
                              deliver=lambda t: sent.append(t) or '# 회의록')
    server = local.ThreadingHTTPServer(('127.0.0.1', 0), local.handler(recorder, 'secret', lambda: server.server_port))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    def post(path, body=b'', token='secret', **headers):
        return json.load(urlopen(Request(f'http://127.0.0.1:{server.server_port}{path}', data=body, headers={'X-Token': token, **headers})))
    try:
        for bad in ({'token': 'wrong'}, {'Host': 'evil.test'}):
            with pytest.raises(HTTPError) as error:
                post('/start', b'{}', **bad)
            assert error.value.code == 403
        post('/start', json.dumps({'title': '기관 미팅'}).encode())
        post('/chunk', '첫 조각 '.encode()); post('/chunk', '둘째'.encode())
        assert next(tmp_path.glob('*.audio')).stat().st_mode & 0o777 == 0o600
        post('/stop')
        deadline = time.monotonic() + 5
        while (state := post('/status'))['busy'] and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        server.shutdown(); server.server_close()
    assert state['minutes'] == '# 회의록' and sent[0]['segments'][0]['text'] == '첫 조각 둘째'
    assert not list(tmp_path.glob('*.audio')) and list(tmp_path.glob('*.json'))


def test_failed_steps_keep_the_recording(tmp_path):
    def fail(_):
        raise RuntimeError
    for options, kept in (({'recognize': fail}, '*.audio'), ({'recognize': lambda _: [], 'deliver': fail}, '*.json')):
        recorder = local.Recorder(tmp_path / kept[2:], 'x', **options)
        recorder.folder.mkdir()
        recorder.start(''); recorder.chunk(b'audio')
        meeting, recorder.current = recorder.current, None
        recorder.process(meeting)
        assert list(recorder.folder.glob(kept)) and not recorder.state['minutes'] and not recorder.state['busy']
