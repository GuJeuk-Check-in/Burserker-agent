"""Fail-closed compatibility patches for the pinned Hermes image, not live updates."""
from pathlib import Path
import argparse


def replace_once(text, old, new):
    if new in text:
        return text
    if text.count(old) != 1:
        raise ValueError('Hermes upstream changed; review compatibility before deployment')
    return text.replace(old, new, 1)


def session_patch(text):
    text = replace_once(text,
        '    shared_session: bool = False\n',
        '    shared_session: bool = False\n    request_lane: Optional[str] = None  # burserker-independent-question-v1\n')
    text = replace_once(text,
        '    _OPTIONAL_TAIL = ("auto_thread_initial_name", "prospective_thread_id")',
        '    _OPTIONAL_TAIL = ("auto_thread_initial_name", "prospective_thread_id", "request_lane")')
    return replace_once(text,
        '    return ":".join(str(part) for part in parts)\n',
        '''    key = ":".join(str(part) for part in parts)
    lane = getattr(source, "request_lane", None)
    if (source.platform == Platform.DISCORD and str(source.scope_id) == "1413450780068937790"
            and isinstance(lane, str) and lane.isdecimal()):
        key += ":question:" + lane
    return key
''')


def ingress_patch(text):
    return replace_once(text,
        '        session_key = self._event_session_key(event)\n        if expected_session_key and session_key != expected_session_key:',
        '''        # burserker-independent-question-v1: keep the first run, fork the second.
        from burserker_concurrency import fork_busy_question
        if not expected_session_key:
            fork_busy_question(self, event)
        session_key = self._event_session_key(event)
        if expected_session_key and session_key != expected_session_key:''')


def voice_patch(text):
    """burserker-meeting-v1: a consented meeting owns captured audio, not the chat agent."""
    text = replace_once(text,
        '                for user_id, pcm_data in completed:\n                    if not self._is_allowed_user(',
        '''                from burserker_meeting import capture as meeting_capture
                if await meeting_capture(self, guild_id, completed):
                    continue  # The meeting took the whole batch.
                for user_id, pcm_data in completed:
                    if not self._is_allowed_user(''')
    text = replace_once(text,
        '                receiver = VoiceReceiver(vc, allowed_user_ids=self._allowed_user_ids)\n',
        '''                receiver = VoiceReceiver(vc, allowed_user_ids=self._allowed_user_ids)
                from burserker_meeting import is_live as meeting_is_live
                receiver._burserker_meeting_live = lambda: meeting_is_live(self, guild_id)
''')
    text = replace_once(text,
        '            allowed = self._allowed_user_ids\n            candidates = [',
        '''            allowed = self._allowed_user_ids
            if getattr(self, "_burserker_meeting_live", bool)():
                # The speaker may have just left: a guess could store someone who never consented.
                return 0
            candidates = [''')
    text = replace_once(text,
        '        from tools.voice_mode_transcript import is_whisper_hallucination\n        tmp_f = ',
        '''        from burserker_meeting import capture as meeting_capture
        if await meeting_capture(self, guild_id, [(user_id, pcm_data)]):
            return
        from tools.voice_mode_transcript import is_whisper_hallucination
        tmp_f = ''')
    text = replace_once(text,
        '            with self._lock:\n                self._buffers[ssrc].extend(pcm)\n',
        '''            with self._lock:
                if getattr(self, "_burserker_meeting_live", bool)():
                    from burserker_meeting import pause as meeting_pause
                    self._buffers[ssrc].extend(meeting_pause(self, ssrc, _timestamp, len(pcm)))
                self._buffers[ssrc].extend(pcm)
''')
    return replace_once(text,
        '        tree = self._client.tree\n        for name, description, args, template, followup in _native_slash_commands():',
        '''        tree = self._client.tree
        from burserker_meeting import register as register_meeting
        register_meeting(self, tree)
        for name, description, args, template, followup in _native_slash_commands():''')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=Path('/opt/hermes'))
    args = parser.parse_args()
    from discord_mentions import patched_source
    changes = [('gateway/session.py', session_patch),
               ('gateway/platforms/base.py', ingress_patch),
               ('plugins/platforms/discord/adapter.py', lambda text: voice_patch(patched_source(text)))]
    # Validate everything before writing any source.
    outputs = []
    for name, transform in changes:
        path = args.root / name
        updated = transform(path.read_text())
        compile(updated, name, 'exec')
        outputs.append((path, updated))
    for path, text in outputs:
        path.write_text(text)


if __name__ == '__main__':
    main()
