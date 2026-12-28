"""Discord voice message -> text for Hermes (HERMES_LOCAL_STT_COMMAND). Runs in /opt/pm, on this server only."""
import fcntl
import os
from pathlib import Path
import sys
import time

WAIT = 60


def main(audio, output, *, root=None, load=None):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from oijwef098234.gujeuk_ai import meeting
    root = Path(root or meeting.ROOT)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    deadline = time.monotonic() + WAIT
    with os.fdopen(os.open(root / 'transcriber.lock', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600), 'w') as lock:
        while True:  # Two speech models at once would not fit in the container's memory.
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise SystemExit('meeting_is_being_transcribed') from None
                time.sleep(1)
        text = ''.join(word for _, word, _ in (load or meeting.whisper)()(audio)).strip()
    (Path(output) / 'transcript.txt').write_text(text, encoding='utf-8')


if __name__ == '__main__':
    main(*sys.argv[1:3])
