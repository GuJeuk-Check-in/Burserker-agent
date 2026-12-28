"""/회의: consent-first Discord voice recording on top of Hermes' own voice receiver.

Installed as burserker_meeting in the pinned image. While a meeting is live the
listen loop hands every utterance here instead of to the chat agent. Audio of
people who did not press the consent button is dropped before it is stored.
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
MAX_SECONDS, EMPTY_SECONDS, OFFLINE_SECONDS, SPLIT_SECONDS = 4 * 3600, 180, 30, 60
BYTES_PER_SECOND = 48000 * 2 * 2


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


class Live:
    def __init__(self, ident, guild, voice, text, starter):
        self.ident, self.guild, self.voice, self.text = ident, guild, voice, text
        self.started, self.consent, self.asked = time.time(), {starter}, {starter}
        self.empty_since, self.offline_since, self.lost, self.stopping = None, None, 0, False
        self.saving = set()


class Meetings:
    def __init__(self, adapter, *, root=None, spawn=asyncio.create_subprocess_exec):
        self.adapter, self.root, self.spawn = adapter, root, spawn
        self.live, self.tasks, self.workers, self.finalizing = {}, set(), {}, set()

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
        """No await here: consent is judged at hand-over and nothing in the batch can be lost."""
        jobs = [asyncio.ensure_future(self.save(live, user_id, pcm, time.time() - live.started))
                for user_id, pcm in items if user_id in live.consent]
        for job in jobs:
            live.saving.add(job)
            job.add_done_callback(live.saving.discard)
        return jobs

    async def save(self, live, user_id, pcm, finish):
        start = max(0, finish - len(pcm) / BYTES_PER_SECOND)
        member = live.guild.get_member(user_id)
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

    async def start(self, guild, voice, text, user, title):
        adapter = self.adapter
        if adapter.is_in_voice_channel(guild.id) or guild.id in self.live:
            return '봇이 이미 통화방에 있어요. 진행 중인 회의나 음성 대화를 먼저 끝내 주세요.'
        try:
            ident = await asyncio.to_thread(self.db, lambda s: s.create(
                title, 'discord', channel=str(text.id), actor=str(user.id)))
        except ValueError:
            return '끝나지 않은 회의 기록이 있어요. `/회의 종료`로 정리하거나 `/회의 취소`로 지워 주세요.'
        live = self.live[guild.id] = Live(ident, guild, voice, text, user.id)
        try:
            await adapter.join_voice_channel(voice)
            if adapter._voice_receivers.get(guild.id) is None:
                raise RuntimeError('receiver_unavailable')
            adapter._cancel_voice_timeout(guild.id)
            await self.ask_consent(live)
            await self.worker(ident)
        except Exception as error:
            logger.warning('Meeting start failed: %s', type(error).__name__)
            live.stopping = True
            await adapter.leave_voice_channel(guild.id)
            self.live.pop(guild.id, None)
            await asyncio.to_thread(self.db, lambda s: s.discard(ident))
            return '통화방에 들어가지 못했어요. 봇의 연결·메시지 권한과 서버 상태를 확인해 주세요. 녹음은 저장하지 않았어요.'
        self.task(self.monitor(live))
        return f'회의를 시작했어요. 끝나면 `/회의 종료`를 실행해 주세요. (회의 ID {ident})'

    async def ask_consent(self, live):
        import discord
        view = discord.ui.View(timeout=None)
        async def agree(interaction):
            user_id = interaction.user.id
            if live.stopping:
                await interaction.response.send_message('이미 끝난 회의예요.', ephemeral=True)
                return
            if user_id not in live.consent:
                receiver = self.adapter._voice_receivers.get(live.guild.id)
                if receiver:
                    forget(receiver, user_id)
                live.consent.add(user_id)
            await interaction.response.send_message('동의했어요. 지금부터의 발언만 기록해요.', ephemeral=True)
        async def refuse(interaction):
            live.consent.discard(interaction.user.id)
            await interaction.response.send_message('기록하지 않아요. 지금부터의 발언은 저장되지 않아요.', ephemeral=True)
        for label, style, callback in (('녹음·전사 동의', discord.ButtonStyle.success, agree),
                                       ('기록하지 않기', discord.ButtonStyle.secondary, refuse)):
            button = discord.ui.Button(label=label, style=style)
            button.callback = callback
            view.add_item(button)
        await live.text.send('🔴 **회의 기록을 시작해요.**\n동의 버튼을 누른 사람의 발언만 전사해요. 시작한 사람은 동의한 것으로 처리해요.\n'
            '음성은 서버 안에서 전사한 뒤 바로 지우고, 전사문은 90일 동안 보관해요. '
            '회의록을 만들 때 전사문은 봇이 쓰는 AI 모델에 전달돼요. 회의록은 이 채널에 올라와요.',
            view=view, allowed_mentions=discord.AllowedMentions.none())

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
                await self.remind(live, people)
                live.empty_since = None if people else (live.empty_since or time.monotonic())
                live.offline_since = (None if self.adapter.is_in_voice_channel(guild_id)
                                      else live.offline_since or time.monotonic())
                if (receiver is None or time.time() - live.started > MAX_SECONDS
                        or live.empty_since and time.monotonic() - live.empty_since > EMPTY_SECONDS
                        or live.offline_since and time.monotonic() - live.offline_since > OFFLINE_SECONDS):
                    await self.stop(live.guild, live.text)  # First: the text channel may be gone too.
                    await live.text.send('통화가 끝났거나 연결이 끊겼거나 최대 시간(4시간)이 지나서 회의 기록을 마쳐요.')
                    return
            except Exception as error:
                logger.warning('Meeting monitor: %s', type(error).__name__)
            await asyncio.sleep(5)

    async def remind(self, live, people):
        import discord
        late = [m for m in people if m.id not in live.asked]
        if late:
            live.asked.update(m.id for m in late)
            await live.text.send(' '.join(m.mention for m in late) + ' 회의를 기록하고 있어요. 위 안내에서 동의 여부를 골라 주세요. 고르기 전에는 기록하지 않아요.',
                allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=late))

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

    async def stop(self, guild, text):
        live = self.live.get(guild.id)
        if live and live.stopping:
            return '이미 회의를 정리하고 있어요.'
        if live:
            await self.leave(live)
            ident, text = live.ident, live.text
        else:
            row = await asyncio.to_thread(self.db, lambda s: s.unfinished())
            if row is None:
                return '진행 중이거나 정리할 회의가 없어요.'
            if row['channel'] != str(text.id):
                return f'<#{row["channel"]}> 채널에서 시작한 회의예요. 그 채널에서 실행해 주세요.'
            ident = row['id']
        if ident in self.finalizing:
            return '회의록을 만들고 있어요. 잠시만 기다려 주세요.'
        await asyncio.to_thread(self.db, lambda s: s.end(ident))
        self.finalizing.add(ident)
        self.task(self.finalize(ident, text, live.lost if live else 0))
        return '회의를 마쳤어요. 남은 음성을 전사한 뒤 이 채널에 회의록을 올릴게요. 회의 길이에 따라 시간이 걸릴 수 있어요.'

    async def cancel(self, guild, text):
        live = self.live.get(guild.id)
        if live and live.stopping:
            return '이미 회의를 정리하고 있어요.'
        if live:
            live.consent.clear()  # Nothing captured from here on, including the final flush.
            await self.leave(live)
            ident = live.ident
        else:
            row = await asyncio.to_thread(self.db, lambda s: s.unfinished())
            if row is None or row['id'] in self.finalizing:
                return '취소할 회의가 없어요.'
            if row['channel'] != str(text.id):
                return f'<#{row["channel"]}> 채널에서 시작한 회의예요. 그 채널에서 실행해 주세요.'
            ident = row['id']
        await asyncio.to_thread(self.db, lambda s: s.discard(ident))
        self.heartbeat(clear=True)
        return '회의를 취소하고 이 회의의 음성과 전사문을 모두 지웠어요.'

    async def status(self, guild):
        live = self.live.get(guild.id)
        if live:
            counts = await asyncio.to_thread(self.db, lambda s: s.counts(live.ident))
            return (f'🔴 기록 중 · {int(time.time() - live.started) // 60}분 · 동의 {len(live.consent)}명 · '
                    f'전사 {counts.get("done", 0)}개 · 대기 {counts.get("audio", 0)}개 · 저장 실패 {live.lost}개')
        row = await asyncio.to_thread(self.db, lambda s: s.unfinished())
        if row:
            return '회의록을 만들고 있어요.' if row['id'] in self.finalizing else '정리하지 못한 회의가 있어요. `/회의 종료`를 실행해 주세요.'
        return '진행 중인 회의가 없어요.'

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

    async def finalize(self, ident, text, lost):
        import discord
        try:
            process = await self.worker(ident)
            if await self.wait(process, 4 * 3600):
                raise RuntimeError('transcriber_failed')
            process = await self.spawn(*self.command(sys.executable, 'summarize', ident),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                env=os.environ | {'PYTHONPATH': os.pathsep.join([SOURCE, '/opt/hermes', os.environ.get('PYTHONPATH', '')])})
            raw, _ = await self.wait(process, 1200, output=True)
            result = json.loads(raw.decode().strip().splitlines()[-1])
            if not result.get('ok'):
                raise RuntimeError('minutes_failed')
            minutes = result['minutes'] + (f'\n저장하지 못한 발언 구간이 {lost}개 있어요.' if lost else '')
            for page in pages(minutes):
                await text.send(page, allowed_mentions=discord.AllowedMentions.none())
            await asyncio.to_thread(self.db, lambda s: s.posted(ident))
        except Exception as error:
            logger.warning('Meeting minutes failed: %s', type(error).__name__)
            await text.send('회의록을 만들지 못했어요. 기록은 남아 있으니 `/회의 종료`를 다시 실행하면 이어서 처리해요.')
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


async def handle(meetings, interaction, action, title):
    access, _ = core()
    if not await meetings.adapter._check_slash_authorization(interaction, '/회의'):
        return
    guild, user = interaction.guild, interaction.user
    roles = {str(r.id) for r in getattr(user, 'roles', [])}
    if guild is None or str(guild.id) != access.GUILD_ID or not roles & access.PM_ROLE_IDS:
        await interaction.response.send_message('회의 기록은 구즉 서버의 PM만 시작하고 끝낼 수 있어요.', ephemeral=True)
        return
    await interaction.response.defer(thinking=True, ephemeral=True)
    try:
        if action == 'start':
            voice = getattr(getattr(user, 'voice', None), 'channel', None)
            reply = (await meetings.start(guild, voice, interaction.channel, user, title) if voice
                     else '먼저 회의할 통화방에 들어간 뒤 다시 실행해 주세요.')
        elif action == 'stop':
            reply = await meetings.stop(guild, interaction.channel)
        elif action == 'cancel':
            reply = await meetings.cancel(guild, interaction.channel)
        else:
            reply = await meetings.status(guild)
    except Exception as error:
        logger.warning('Meeting command failed: %s', type(error).__name__)
        reply = '회의 명령을 처리하지 못했어요. `/회의 상태`로 확인해 주세요.'
    await interaction.followup.send(reply, ephemeral=True)


def register(adapter, tree):
    """Never let an optional command stop the gateway from starting."""
    try:
        from discord import app_commands
        meetings = adapter._burserker_meetings = Meetings(adapter)

        @tree.command(name='회의', description='통화방 회의를 동의받아 기록하고 회의록을 만들어요 (PM 전용)')
        @app_commands.rename(action='동작', title='제목')
        @app_commands.describe(action='시작·종료·상태·취소', title='회의 제목 (시작할 때만)')
        @app_commands.choices(action=[app_commands.Choice(name=n, value=v) for n, v in
            (('시작', 'start'), ('종료', 'stop'), ('상태', 'status'), ('취소', 'cancel'))])
        async def meeting_command(interaction, action: str, title: str = ''):
            await handle(meetings, interaction, action, title)
    except Exception as error:
        logger.warning('Meeting command unavailable: %s', type(error).__name__)
