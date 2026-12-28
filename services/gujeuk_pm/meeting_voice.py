"""/회의: announced Discord voice recording on top of Hermes' own voice receiver.

Installed as burserker_meeting in the pinned image. While a meeting is live the
listen loop hands every utterance here instead of to the chat agent. The team
agreed to be recorded, so everyone is included unless they opted out. Audio of bots, of
people who opted out, and of anyone who could not be shown the notice is never stored.
"""
from array import array
import asyncio
import json
import logging
import os
from pathlib import Path
import shutil
import sys
import time
import wave

logger = logging.getLogger(__name__)
SOURCE = '/opt/data/workspace/gujeuk-pm/src'
MAX_SECONDS, EMPTY_SECONDS, OFFLINE_SECONDS, SPLIT_SECONDS = 4 * 3600, 15, 30, 60
BYTES_PER_SECOND = 48000 * 2 * 2
GONE = 404  # The channel was deleted. Missing permission (403) can be given back.
RETRY_SECONDS = 30
MAX_PAUSE = 3  # Longer than Hermes' end-of-utterance silence.
SHORTEST = 0.1  # Hermes drops anything under 0.5 s, which loses answers such as '네'.


def core():
    if SOURCE not in sys.path:
        sys.path.insert(0, SOURCE)
    from oijwef098234.gujeuk_ai import access, meeting
    return access, meeting


def write_wav(path, pcm):
    """48 kHz stereo -> 16 kHz mono, stdlib only, private file."""
    mono = array('h', pcm[:len(pcm) // 4 * 4])[::2]
    mono = mono[:len(mono) // 3 * 3]
    small = array('h', [(a + b + c) // 3 for a, b, c in zip(mono[::3], mono[1::3], mono[2::3])])
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as raw, wave.open(raw, 'wb') as out:
        out.setnchannels(1); out.setsampwidth(2); out.setframerate(16000)
        out.writeframes(small.tobytes())


def pause(receiver, ssrc, timestamp, size):
    """Discord sends nothing while someone is quiet. Put that silence back, or words run together."""
    clocks = receiver.__dict__.setdefault('_burserker_rtp', {})
    previous, clocks[ssrc] = clocks.get(ssrc), timestamp
    if previous is None or not receiver._buffers.get(ssrc):
        return b''
    missing = ((timestamp - previous) & 0xFFFFFFFF) - size // 4
    return bytes(missing * 4) if 0 < missing <= MAX_PAUSE * 48000 else b''


def split_long(receiver):
    """Someone talking (or background noise) without pauses must not grow memory forever."""
    ready = []
    with receiver._lock:
        for ssrc, buffer in receiver._buffers.items():
            user = receiver._ssrc_to_user.get(ssrc)
            if user and len(buffer) >= SPLIT_SECONDS * BYTES_PER_SECOND:
                ready.append((user, bytes(buffer)))
                buffer.clear()
    return ready


def forget(receiver, user_id):
    """Drop unfinished speech of this person, and speech nobody is identified for yet."""
    with receiver._lock:
        for ssrc, buffer in receiver._buffers.items():
            if receiver._ssrc_to_user.get(ssrc, user_id) == user_id:
                buffer.clear()


def pages(text, limit=1900):
    page = ''
    for line in text.splitlines():
        for part in [line[i:i + limit] for i in range(0, len(line), limit)] or ['']:
            if page and len(page) + len(part) + 1 > limit:
                yield page
                page = ''
            page += ('\n' if page else '') + part
    if page.strip():
        yield page


def sees(channel, member):
    try:
        if getattr(channel, 'is_private', bool)():
            return False  # A private thread: membership is unknown, so use the call's own chat.
        return bool(channel.permissions_for(member).view_channel)
    except Exception:
        return False


class Live:
    def __init__(self, ident, guild, voice, text, refused):
        self.ident, self.guild, self.voice, self.text = ident, guild, voice, text
        self.started, self.refused, self.told, self.dropping = time.time(), set(refused), set(), False
        self.telling, self.retry = asyncio.Lock(), {}
        self.empty_since, self.offline_since, self.lost, self.stopping = None, None, 0, False
        self.saving = set()


class Meetings:
    def __init__(self, adapter, *, root=None, spawn=asyncio.create_subprocess_exec):
        self.adapter, self.root, self.spawn = adapter, root, spawn
        self.live, self.tasks, self.workers, self.finalizing = {}, set(), {}, set()
        self.turn = asyncio.Lock()  # Starting, ending and resuming never overlap.
        self.queue = asyncio.Lock()  # Leftover audio is transcribed one meeting at a time.

    def store(self):
        _, meeting = core()
        return meeting.MeetingStore(self.root or meeting.ROOT)

    def db(self, action):
        store = self.store()
        try:
            return action(store)
        finally:
            store.close()

    def task(self, coroutine):
        item = asyncio.ensure_future(coroutine)
        self.tasks.add(item)
        item.add_done_callback(self.tasks.discard)

    # --- audio ---

    async def capture(self, guild_id, items):
        """Take a whole batch, or return False when no meeting owns this audio."""
        live = self.live.get(guild_id)
        if live is None:
            return False
        jobs = self.schedule(live, items)
        if jobs:
            await asyncio.wait(jobs)  # Leaving cancels the listen loop, not these writes.
        return True

    def schedule(self, live, items):
        """No await here: opt-outs are judged at hand-over and nothing in the batch can be lost."""
        jobs = [asyncio.ensure_future(self.save(live, user_id, pcm, time.time() - live.started))
                for user_id, pcm in items if not live.dropping and user_id not in live.refused]
        for job in jobs:
            live.saving.add(job)
            job.add_done_callback(live.saving.discard)
        return jobs

    async def save(self, live, user_id, pcm, finish):
        start = max(0, finish - len(pcm) / BYTES_PER_SECOND)
        member = live.guild.get_member(user_id)
        if getattr(member, 'bot', False):
            return
        if user_id not in live.told and member:  # Joined and spoke before the monitor noticed.
            await self.tell(live, [member])
        if user_id not in live.told or user_id in live.refused:
            return
        name = getattr(member, 'display_name', '') or '이름 미확인'
        def write(store):
            if shutil.disk_usage(store.root).free < 1024 ** 3:
                raise OSError('low_disk')
            store.add(live.ident, name, start, finish, write_audio=lambda path: write_wav(path, pcm))
        try:
            await asyncio.to_thread(self.db, write)
        except Exception as error:
            live.lost += 1
            logger.warning('Meeting audio not saved: %s', type(error).__name__)

    # --- lifecycle ---

    async def start(self, guild, voice, text, user):
        adapter = self.adapter
        if adapter.is_in_voice_channel(guild.id) or guild.id in self.live:
            return '봇이 이미 통화방에 있어요. 진행 중인 음성 대화를 먼저 끝내 주세요.'
        try:
            ident = await asyncio.to_thread(self.db, lambda s: s.create(
                '', 'discord', channel=str(text.id), actor=str(user.id)))
        except ValueError:
            return '끝나지 않은 회의 기록이 있어요. 잠시 뒤 `/회의`를 다시 실행해 주세요.'
        live = self.live[guild.id] = Live(ident, guild, voice, text,
                                          await asyncio.to_thread(self.db, lambda s: s.refusals()))
        try:
            await adapter.join_voice_channel(voice)
            receiver = adapter._voice_receivers.get(guild.id)
            if receiver is None:
                raise RuntimeError('receiver_unavailable')
            receiver.MIN_SPEECH_DURATION = SHORTEST
            adapter._cancel_voice_timeout(guild.id)
            people = [m for m in getattr(voice, 'members', []) if not m.bot]
            await self.tell(live, people)
            if people and not live.told:
                raise RuntimeError('notice_not_delivered')
            await self.worker(ident)
        except Exception as error:
            logger.warning('Meeting start failed: %s', type(error).__name__)
            live.stopping = True
            await adapter.leave_voice_channel(guild.id)
            self.live.pop(guild.id, None)
            await asyncio.to_thread(self.db, lambda s: s.discard(ident))
            return '통화방에 들어가지 못했어요. 봇의 연결·메시지 권한과 서버 상태를 확인해 주세요. 녹음은 저장하지 않았어요.'
        self.task(self.monitor(live))
        return f'회의를 시작했어요. 통화방에서 모두 나가면 자동으로 끝나고 회의록을 올려요. (회의 ID {ident})' + self.untold(live)

    async def tell(self, live, people):
        """Send the notice where each person can read it. Only people it was delivered for are recorded."""
        async with live.telling:  # Their next utterance waits here until the notice is really out.
            clock = time.monotonic()
            new = [m for m in people if m.id not in live.told and clock >= live.retry.get(m.id, 0)]
            call = self.call(live)
            for channel in (live.text, call):
                group = [m for m in new if m.id not in live.told and sees(channel, m)]
                if not group:
                    continue
                try:
                    await asyncio.wait_for(self.notice(live, channel, group), 20)
                    live.told.update(m.id for m in group)
                except Exception as error:
                    logger.warning('Recording notice not delivered: %s', type(error).__name__)
            again = time.monotonic() + RETRY_SECONDS  # From now: slow sends must not use up the pause.
            live.retry.update({m.id: again for m in new if m.id not in live.told})

    def call(self, live):
        """The bot may have been moved since the meeting started."""
        client = self.adapter._voice_clients.get(live.guild.id)
        return getattr(client, 'channel', None) or live.voice

    def untold(self, live):
        count = sum(not m.bot and m.id not in live.told for m in getattr(self.call(live), 'members', []))
        return f'\n⚠️ 안내를 보내지 못한 {count}명은 기록하지 않고 있어요. 봇의 메시지 권한을 확인해 주세요.' if count else ''

    async def notice(self, live, channel, people):
        import discord
        view = discord.ui.View(timeout=None)
        async def agree(interaction):
            user_id, now = interaction.user.id, self.live.get(live.guild.id)
            if now and user_id in now.refused:
                self.drop_unfinished(now, user_id)
                now.refused.discard(user_id)
            await asyncio.to_thread(self.db, lambda s: s.refuse(user_id, False))
            await interaction.response.send_message('다시 기록해요. 다음 회의에서도 기록해요.', ephemeral=True)
        async def refuse(interaction):
            user_id = interaction.user.id
            now = self.live.get(live.guild.id)  # The button may belong to an earlier meeting.
            if now:
                now.refused.add(user_id)  # Before anything that can wait or fail.
                self.drop_unfinished(now, user_id)
            await asyncio.to_thread(self.db, lambda s: s.refuse(user_id, True))
            await interaction.response.send_message(
                '지금부터의 발언은 저장하지 않아요. 다음 회의에서도 `다시 기록하기`를 누르기 전까지 기록하지 않아요.', ephemeral=True)
        for label, style, callback in (('기록하지 않기', discord.ButtonStyle.secondary, refuse),
                                       ('다시 기록하기', discord.ButtonStyle.secondary, agree)):
            button = discord.ui.Button(label=label, style=style)
            button.callback = callback
            view.add_item(button)
        await channel.send((' '.join(m.mention for m in people) + '\n' if people else '') + '🔴 **회의를 기록해요.**\n통화방에 있는 사람의 발언을 모두 기록해요. 원하지 않으면 `기록하지 않기`를 눌러 주세요.\n'
            '음성은 서버 안에서 전사한 뒤 바로 지우고, 전사문은 90일 동안 보관해요. '
            '회의록을 만들 때 전사문은 봇이 쓰는 AI 모델에 전달돼요. 회의록은 회의를 시작한 채널에 올라와요.',
            view=view, allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=people))

    def drop_unfinished(self, live, user_id):
        receiver = self.adapter._voice_receivers.get(live.guild.id)
        if receiver:
            forget(receiver, user_id)

    async def monitor(self, live):
        guild_id = live.guild.id
        while self.live.get(guild_id) is live and not live.stopping:
            try:
                self.heartbeat()
                receiver = self.adapter._voice_receivers.get(guild_id)
                if receiver:
                    await self.capture(guild_id, split_long(receiver))
                client = self.adapter._voice_clients.get(guild_id)
                people = [m for m in getattr(getattr(client, 'channel', None), 'members', []) if not m.bot]
                await self.tell(live, people)
                live.empty_since = None if people else (live.empty_since or time.monotonic())
                live.offline_since = (None if self.adapter.is_in_voice_channel(guild_id)
                                      else live.offline_since or time.monotonic())
                if (receiver is None or time.time() - live.started > MAX_SECONDS
                        or live.empty_since and time.monotonic() - live.empty_since > EMPTY_SECONDS
                        or live.offline_since and time.monotonic() - live.offline_since > OFFLINE_SECONDS):
                    await self.stop(live.guild)  # First: the text channel may be gone too.
                    await live.text.send('회의가 끝나서 기록을 마쳤어요. 전체 내용을 정리해서 회의록을 올릴게요.')
                    return
            except Exception as error:
                logger.warning('Meeting monitor: %s', type(error).__name__)
            await asyncio.sleep(5)

    async def leave(self, live):
        guild_id = live.guild.id
        live.stopping = True
        receiver = self.adapter._voice_receivers.get(guild_id)
        self.schedule(live, receiver.flush_pending() if receiver else [])
        client = None if self.adapter.is_in_voice_channel(guild_id) else self.adapter._voice_clients.get(guild_id)
        try:
            await self.adapter.leave_voice_channel(guild_id)
            if client:  # Hermes skips a lost connection, which could rejoin later without a receiver.
                try:
                    await asyncio.wait_for(client.disconnect(force=True), 10)
                except Exception as error:
                    logger.warning('Lost voice connection not closed: %s', type(error).__name__)
        finally:
            self.live.pop(guild_id, None)
            await asyncio.gather(*live.saving, return_exceptions=True)

    async def stop(self, guild):
        async with self.turn:
            return await self.finish(guild)

    async def finish(self, guild):
        live = self.live.get(guild.id)
        if live is None or live.stopping:
            return '이미 끝난 회의예요.'
        await self.leave(live)
        await self.process(live.ident, live.text, live.lost)
        return '회의를 마쳤어요. 전체 내용을 정리해서 회의록을 올릴게요. 회의 길이에 따라 시간이 걸릴 수 있어요.'

    async def process(self, ident, text, lost=0):
        self.finalizing.add(ident)
        try:
            await asyncio.to_thread(self.db, lambda s: s.end(ident))
        except BaseException:
            self.finalizing.discard(ident)  # The next /회의 can pick it up again.
            raise
        self.task(self.finalize(ident, text, lost))

    async def left(self, guild):
        """Meetings that a restart or a failed post left behind."""
        live = self.live.get(guild.id)
        rows = await asyncio.to_thread(self.db, lambda s: s.leftovers())
        return [r for r in rows if r['id'] not in self.finalizing and not (live and r['id'] == live.ident)]

    async def resume(self, guild, idents):
        """Minutes go to the channel each meeting started in; other channels may have another audience."""
        made = lost = failed = 0
        async with self.turn:
            for row in await self.left(guild):
                if row['id'] not in idents:
                    continue  # Left behind after the question was asked.
                try:
                    text = guild.get_channel_or_thread(int(row['channel']))
                    if text is None:
                        try:
                            text = await guild.fetch_channel(int(row['channel']))  # For example an archived thread.
                        except Exception as error:
                            if getattr(error, 'status', None) != GONE:
                                raise
                    await self.process(row['id'], text)
                    made, lost = made + 1, lost + (text is None)
                except Exception as error:
                    logger.warning('Leftover meeting not resumed: %s', type(error).__name__)
                    failed += 1
            busy = guild.id in self.live
        if not made and not failed:
            return '정리할 회의가 없어요.'
        reply = [f'회의 {made}개의 회의록을 만들어서 각 회의를 시작한 채널에 올릴게요.'
                 + (' 지금 회의가 끝난 뒤에 시작해요.' if busy else '')] if made else []
        if lost:
            reply.append(f'{lost}개는 채널이 없어져서 올리지 않고 보관만 할게요. PM 전용 채널에서 저에게 물어보면 볼 수 있어요.')
        if failed:
            reply.append(f'{failed}개는 처리하지 못했어요. 봇의 채널 권한을 확인한 뒤 `/회의`를 다시 실행해 주세요.')
        return '\n'.join(reply)

    async def erase(self, guild, idents):
        async with self.turn:
            rows = [r for r in await self.left(guild) if r['id'] in idents]
            for row in rows:
                await asyncio.to_thread(self.db, lambda s, ident=row['id']: s.discard(ident))
        return f'남아 있던 회의 {len(rows)}개의 음성, 전사문, 회의록을 모두 지웠어요.'

    async def cancel(self, guild):
        async with self.turn:
            return await self.drop(guild)

    async def drop(self, guild):
        live = self.live.get(guild.id)
        if live is None or live.stopping:
            return '이미 끝난 회의예요.'
        live.dropping = True  # Nothing captured from here on, including the final flush.
        await self.leave(live)
        await asyncio.to_thread(self.db, lambda s: s.discard(live.ident))
        self.heartbeat(clear=True)
        return '회의를 취소하고 이 회의의 음성과 전사문을 모두 지웠어요.'

    async def open(self, guild, voice, text, user):
        """(reply, buttons): start here, or show what can be done with a running or leftover meeting."""
        async with self.turn:
            live = self.live.get(guild.id)
            if live:  # Perhaps someone else started it while this waited.
                return await self.status(live), None if live.stopping else self.controls(live)
            rows = await self.left(guild)
            if voice is None:
                reply = '먼저 회의할 통화방에 들어간 뒤 `/회의`를 실행해 주세요.'
            else:
                for row in rows:  # Closed, but neither transcribed further nor posted until a person decides.
                    await asyncio.to_thread(self.db, lambda s, ident=row['id']: s.end(ident))
                reply = await self.start(guild, voice, text, user)
        if not rows:
            return reply, None
        idents = {r['id'] for r in rows}  # The buttons stay for minutes; never touch a meeting not listed here.
        return (reply + f'\n정리하지 못한 이전 회의가 {len(rows)}개 있어요. 회의록을 만들지 지울지 골라 주세요. '
                '지우면 음성과 전사문은 물론 이미 만든 회의록도 지워져요.',
                self.buttons((('회의록 만들기', 'primary', lambda g: self.resume(g, idents)),
                              ('모두 지우기', 'danger', lambda g: self.erase(g, idents))), guild))

    async def status(self, live):
        counts = await asyncio.to_thread(self.db, lambda s: s.counts(live.ident))
        return (f'🔴 회의를 기록하고 있어요 · {int(time.time() - live.started) // 60}분 · 발언 {sum(counts.values())}개 · '
                f'기록 제외 {len(live.refused)}명 · 저장 실패 {live.lost}개\n통화방에서 모두 나가면 자동으로 끝나요.' + self.untold(live))

    def controls(self, live):
        def only(action):
            async def run(guild):  # An old button must not end a newer meeting.
                return await action(guild) if self.live.get(guild.id) is live else '이미 끝난 회의예요.'
            return run
        return self.buttons((('지금 끝내기', 'primary', only(self.stop)), ('취소하고 지우기', 'danger', only(self.cancel))), live.guild)

    def buttons(self, choices, guild):
        import discord
        view = discord.ui.View(timeout=600)
        for label, style, action in choices:
            async def press(interaction, action=action):
                await interaction.response.defer(thinking=True, ephemeral=True)
                try:
                    reply = await action(guild)
                except Exception as error:
                    logger.warning('Meeting button failed: %s', type(error).__name__)
                    reply = '처리하지 못했어요. 잠시 뒤 `/회의`를 다시 실행해 주세요.'
                await interaction.followup.send(reply, ephemeral=True)
            button = discord.ui.Button(label=label, style=getattr(discord.ButtonStyle, style))
            button.callback = press
            view.add_item(button)
        return view

    # --- processing ---

    def heartbeat(self, *, clear=False):
        """Deployments treat a fresh marker as busy, so they never cut off a meeting."""
        _, meeting = core()
        marker = Path(self.root or meeting.ROOT) / 'active'
        if clear:
            marker.unlink(missing_ok=True)
        else:
            marker.touch(mode=0o600)

    def command(self, python, mode, ident):
        _, meeting = core()
        return [python, '-B', '-m', 'oijwef098234.gujeuk_ai.meeting', mode, '--id', ident,
                '--root', str(self.root or meeting.ROOT)]

    async def worker(self, ident):
        process = self.workers.get(ident)
        if process is None or process.returncode is not None:
            # Separate environment and minimal variables: no Discord or model credentials.
            self.workers[ident] = await self.spawn('nice', '-n', '10',
                *self.command('/opt/pm/bin/python', 'transcribe', ident), stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL, env={'PATH': os.defpath, 'PYTHONPATH': SOURCE,
                    'HOME': '/tmp', 'HF_HUB_OFFLINE': '1', 'PYTHONDONTWRITEBYTECODE': '1'})
        return self.workers[ident]

    async def wait(self, process, seconds, *, output=False):
        job = asyncio.ensure_future(process.communicate() if output else process.wait())
        deadline = time.monotonic() + seconds
        while not job.done():
            self.heartbeat()
            if time.monotonic() > deadline:
                process.kill()
                await job
                raise TimeoutError('meeting_processing_timeout')
            await asyncio.wait({job}, timeout=5)
        return job.result()

    async def transcribe(self, ident):
        if await self.wait(await self.worker(ident), 4 * 3600):
            raise RuntimeError('transcriber_failed')

    async def finalize(self, ident, text, lost):
        import discord
        posting = False
        try:
            if ident in self.workers:
                await self.transcribe(ident)
            elif await asyncio.to_thread(self.db, lambda s: s.pending(ident)):
                async with self.queue:
                    # A running meeting holds the speech model; waiting for it must not use up the time limit.
                    while any(p.returncode is None for i, p in self.workers.items() if i != ident):
                        await asyncio.sleep(5)
                    await self.transcribe(ident)
            process = await self.spawn(*self.command(sys.executable, 'summarize', ident),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                env=os.environ | {'PYTHONPATH': os.pathsep.join([SOURCE, '/opt/hermes', os.environ.get('PYTHONPATH', '')])})
            raw, _ = await self.wait(process, 1200, output=True)
            result = json.loads(raw.decode().strip().splitlines()[-1])
            if not result.get('ok'):
                raise RuntimeError('minutes_failed')
            minutes = result['minutes'] + (f'\n저장하지 못한 발언 구간이 {lost}개 있어요.' if lost else '')
            posting = True
            for page in pages(minutes) if text else ():
                await text.send(page, allowed_mentions=discord.AllowedMentions.none())
            await asyncio.to_thread(self.db, lambda s: s.posted(ident))
        except Exception as error:
            logger.warning('Meeting minutes failed: %s', type(error).__name__)
            if posting and getattr(error, 'status', None) == GONE:
                await asyncio.to_thread(self.db, lambda s: s.posted(ident))  # Kept for PMs; retrying cannot help.
            elif text:
                try:
                    await text.send('회의록을 만들거나 올리지 못했어요. 기록은 남아 있으니 `/회의`를 다시 실행하면 이어서 처리할 수 있어요.')
                except Exception as failure:  # Still offered by the next /회의.
                    logger.warning('Meeting failure not reported: %s', type(failure).__name__)
        finally:
            self.workers.pop(ident, None)
            self.finalizing.discard(ident)
            if not self.live:
                self.heartbeat(clear=True)


async def capture(adapter, guild_id, items):
    meetings = getattr(adapter, '_burserker_meetings', None)
    return bool(meetings and await meetings.capture(guild_id, items))


def is_live(adapter, guild_id):
    meetings = getattr(adapter, '_burserker_meetings', None)
    return bool(meetings and guild_id in meetings.live)


async def handle(meetings, interaction):
    """One command: start here, or show the running meeting with its buttons."""
    access, _ = core()
    if not await meetings.adapter._check_slash_authorization(interaction, '/회의'):
        return
    guild, user = interaction.guild, interaction.user
    roles = {str(r.id) for r in getattr(user, 'roles', [])}
    if guild is None or str(guild.id) != access.GUILD_ID or not roles & access.PM_ROLE_IDS:
        await interaction.response.send_message('회의 기록은 구즉 서버의 PM만 시작하고 끝낼 수 있어요.', ephemeral=True)
        return
    await interaction.response.defer(thinking=True, ephemeral=True)
    extra = {}
    try:
        voice = getattr(getattr(user, 'voice', None), 'channel', None)
        reply, view = await meetings.open(guild, voice, interaction.channel, user)
        if view:
            extra['view'] = view
    except Exception as error:
        logger.warning('Meeting command failed: %s', type(error).__name__)
        reply, extra = '회의 명령을 처리하지 못했어요. 잠시 뒤 `/회의`를 다시 실행해 주세요.', {}
    await interaction.followup.send(reply, ephemeral=True, **extra)


def register(adapter, tree):
    """Never let an optional command stop the gateway from starting."""
    try:
        meetings = adapter._burserker_meetings = Meetings(adapter)

        @tree.command(name='회의', description='통화방 회의를 기록하고 회의록을 만들어요 (PM 전용)')
        async def meeting_command(interaction):
            await handle(meetings, interaction)
    except Exception as error:
        logger.warning('Meeting command unavailable: %s', type(error).__name__)
