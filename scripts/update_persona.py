"""Owner-only: add/refresh the general-assistant section in the live SOUL.md.

SOUL.md is private server data, so a Git deployment cannot change it. Default is
a dry run; --apply keeps a private backup. Text outside the markers is untouched.
"""
from datetime import datetime, timezone
from pathlib import Path
import argparse
import json
import os
import shutil

BEGIN, END = '<!-- burserker-general:begin -->', '<!-- burserker-general:end -->'


def merged(original, policy):
    section = (BEGIN + '\n## 범용 도우미\n' + policy
               + '\n위 내용은 답변 주제를 업무로 제한하는 다른 문구보다 우선해요. '
               '권한·확인·비밀정보 보호 규칙은 그대로 유지해요.\n' + END)
    if original.count(BEGIN) != original.count(END) or original.count(BEGIN) > 1:
        raise ValueError('persona_markers_need_review')
    if BEGIN not in original:
        return original.rstrip() + '\n\n' + section + '\n'
    start, end = original.index(BEGIN), original.index(END) + len(END)
    if end <= start:
        raise ValueError('persona_markers_need_review')
    return original[:start] + section + original[end:]


def update(soul, backups, policy, *, apply=False):
    if soul.is_symlink() or backups.is_symlink():
        raise ValueError('symlink_rejected')
    original = soul.read_text()
    text = merged(original, policy)
    result = {'changed': text != original, 'applied': False}
    if not apply or text == original:
        return result
    stat = soul.stat()
    backups.mkdir(parents=True, exist_ok=True, mode=0o700)
    saved = backups / ('SOUL-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '.md')
    shutil.copyfile(soul, saved)
    saved.chmod(0o600)
    temporary = soul.with_name('SOUL.md.' + str(os.getpid()) + '.tmp')
    try:
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as stream:
            stream.write(text)
        temporary.chmod(stat.st_mode & 0o777)
        os.chown(temporary, stat.st_uid, stat.st_gid)
        if soul.read_text() != original:
            raise ValueError('persona_changed_concurrently')
        temporary.replace(soul)
    finally:
        temporary.unlink(missing_ok=True)
    return result | {'applied': True, 'backup': saved.name}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('/opt/data'))
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    from oijwef098234.gujeuk_ai.guide import GENERAL_POLICY
    print(json.dumps(update(args.root / 'SOUL.md', args.root / 'backups/persona',
                            GENERAL_POLICY, apply=args.apply)))


if __name__ == '__main__':
    main()
