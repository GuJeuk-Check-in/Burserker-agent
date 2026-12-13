"""Persistent Discord PM working preferences, separate from tool permissions."""
from contextlib import closing
from pathlib import Path
import re
import sqlite3

from .access import AccessDenied, GUILD_ID, authorize, discord_get
from .notion_snapshot import private_delivery

PATH = Path('/opt/data/pm-workspace/pm-preferences.db')


def invoke(params, *, context=None, get=discord_get, path=PATH):
    if context is None:
        from gateway.session_context import get_session_env
        context = {k: get_session_env('HERMES_SESSION_' + k.upper())
                   for k in ('platform', 'scope_id', 'actor_id', 'chat_id', 'thread_id', 'message_id')}
    op = params['op']
    actor = context['actor_id']
    authorize(op, platform=context['platform'], guild_id=context['scope_id'], actor_id=actor, get=get)
    private_delivery(context, get)
    data = params.get('data', {})
    if op != 'pm_preferences':
        if str(get('/guilds/' + GUILD_ID).get('owner_id')) != actor:
            raise AccessDenied('서버 소유자만 팀 공통 규칙을 변경할 수 있어요.')
        origin = context.get('thread_id') or context['chat_id']
        msg = get(f'/channels/{origin}/messages/{context["message_id"]}')
        if (str(msg.get('channel_id')) != origin or str(msg.get('id')) != context['message_id']
                or str(msg.get('author', {}).get('id')) != actor or msg['author'].get('bot')):
            raise AccessDenied('현재 작성자의 메시지를 확인할 수 없어요.')
        key = data.get('key', '')
        if not isinstance(key, str) or not re.fullmatch(r'[\w가-힣 -]{1,48}', key) or not key.strip():
            raise ValueError('invalid_rule_name')
        if op == 'save_pm_preference':
            value = data.get('text')
            if (not isinstance(value, str) or not 1 <= len(value.strip()) <= 600
                    or value not in msg.get('content', '') or re.search(r'ntn_|secret_|gh[pousr]_|sk-', value)):
                raise ValueError('rule_must_quote_current_request')
        elif op != 'remove_pm_preference' or key not in msg.get('content', ''):
            raise ValueError('name_the_rule_to_remove')
    if path.is_symlink():
        raise ValueError('unsafe_rules_path')
    if op == 'pm_preferences' and not path.exists():
        return {'ok': True, 'result': {'rules': {}}}
    with closing(sqlite3.connect(path, isolation_level=None, timeout=10)) as db:
        path.chmod(0o600)
        db.execute('CREATE TABLE IF NOT EXISTS rules (name TEXT PRIMARY KEY, body TEXT NOT NULL)')
        db.execute('BEGIN IMMEDIATE')
        if op == 'save_pm_preference':
            if not db.execute('SELECT 1 FROM rules WHERE name=?', (key,)).fetchone() and db.execute('SELECT count(*) FROM rules').fetchone()[0] >= 24:
                raise ValueError('rule_limit')
            db.execute('INSERT OR REPLACE INTO rules VALUES (?,?)', (key, value))
        elif op == 'remove_pm_preference':
            if not db.execute('DELETE FROM rules WHERE name=?', (key,)).rowcount:
                raise ValueError('unknown_rule')
        rules = dict(db.execute('SELECT name,body FROM rules ORDER BY name'))
        db.commit()
    return {'ok': True, 'result': {'rules': rules}}


def turn_context(**kwargs):
    """Inject private preferences only after validating this Discord audience."""
    if not PATH.is_file():
        return None
    from gateway.session_context import get_session_env
    if get_session_env('HERMES_SESSION_SCOPE_ID') != GUILD_ID:
        return None
    try:
        rules = invoke({'op': 'pm_preferences'})['result']['rules']
    except AccessDenied:
        return None
    if rules:
        import json
        return {'context': 'PM 소유자가 저장한 업무 선호예요. 기존 권한·발송 확인 조건 안에서 적용하세요.\n'
                + json.dumps(rules, ensure_ascii=False)}
