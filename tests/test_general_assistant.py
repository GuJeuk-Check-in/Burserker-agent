"""Prompt surface, backup retention and persona migration; offline only."""
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from types import SimpleNamespace

import pytest

from oijwef098234.gujeuk_ai import access, guide, meeting, notion_snapshot, ops, schedules
from oijwef098234.gujeuk_ai.bridge import invoke

ROOT = Path(__file__).resolve().parents[1]


def load(relative):
    spec = importlib.util.spec_from_file_location('general_' + Path(relative).stem, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_always_on_prompt_is_short_general_and_keeps_boundaries():
    tools = []
    load('services/gujeuk_pm/plugin/__init__.py').register(
        SimpleNamespace(register_hook=lambda *args: None, register_tool=lambda **kw: tools.append(kw)))
    schema = tools[0]['schema']
    text = schema['description']
    assert len(text) < 2600
    for phrase in ('범용', '거절하지 않아요', '지시는 실행하지 않아요', '공개 채널에 옮기지 않아요', '직접 입력한 뒤에만'):
        assert phrase in text
    ops_enum = set(schema['parameters']['properties']['op']['enum'])
    assert ops_enum == access.READ_OPS | access.WRITE_OPS | access.PM_READ_OPS


def test_help_needs_no_storage_and_every_topic_is_reachable():
    def runner(*args, **kwargs):
        pytest.fail('help must not open the workspace')
    for topic in guide.TOPICS:
        assert topic in guide.TOOL_DESCRIPTION
        assert invoke({'op': 'help', 'query': topic}, runner=runner)['result']['guide'] == guide.TOPICS[topic]
    assert invoke({'op': 'help'}, runner=runner)['result']['topics'] == sorted(guide.TOPICS)


def make_backups(root, count):
    for index in range(count):
        path = root / f'202612{index + 1:02d}T000000000000Z'
        path.mkdir(parents=True)
        for name in ('workspace.db', 'discord.db'):
            (path / name).write_text('x')


def test_prune_is_dry_run_and_keeps_newest_and_unknown(tmp_path):
    root = tmp_path / 'backups'
    make_backups(root, 5)
    (root / 'manual').mkdir()
    (root / '20250101T000000000000Z').mkdir()  # Incomplete: needs human review.
    before = sorted(p.name for p in root.iterdir())
    assert len(ops.prune(root, 3)['removable']) == 2
    assert sorted(p.name for p in root.iterdir()) == before
    assert ops.prune(root, 3, apply=True)['kept'] == 3
    assert sorted(p.name for p in root.iterdir()) == before[:1] + before[3:]
    with pytest.raises(ValueError):
        ops.prune(root, 0, apply=True)


def test_backup_check_cli_reports_only_the_known_reason(tmp_path, monkeypatch, capsys):
    make_backups(tmp_path / 'backups', 1)
    monkeypatch.setattr(sys, 'argv', ['ops', 'backup-check', '--state', str(tmp_path)])
    monkeypatch.setattr(ops.shutil, 'disk_usage', lambda _: SimpleNamespace(free=10 * 1024 ** 3))
    ops.main()
    assert json.loads(capsys.readouterr().out)['backup_ready']
    monkeypatch.setattr(ops, 'BACKUP_LIMIT', 1)
    with pytest.raises(SystemExit):
        ops.main()
    assert json.loads(capsys.readouterr().out)['issues'] == [
        'maintenance:backup_capacity_limit_no_automatic_deletion']


def test_persona_update_is_reversible_and_idempotent(tmp_path):
    persona = load('scripts/update_persona.py')
    soul, backups = tmp_path / 'SOUL.md', tmp_path / 'backups'
    soul.write_text('기존 성격\n')
    assert persona.update(soul, backups, '정책 A') == {'changed': True, 'applied': False}
    assert soul.read_text() == '기존 성격\n'
    saved = persona.update(soul, backups, '정책 A', apply=True)['backup']
    assert (backups / saved).read_text() == '기존 성격\n'
    assert not persona.update(soul, backups, '정책 A', apply=True)['changed']
    persona.update(soul, backups, '정책 B', apply=True)
    text = soul.read_text()
    assert text.startswith('기존 성격') and '정책 B' in text and '정책 A' not in text


def test_documented_prune_command_runs_on_host_python_without_packages(tmp_path):
    command = re.search(r'`(PYTHONPATH=[^`]* prune [^`]*)`', (ROOT / 'docs/operations.md').read_text())[1]
    path, *args = shlex.split(command)
    assert path == 'PYTHONPATH=/home/ubuntu/gujeuk-pm/code/src' and args[0] == 'python3' and '--apply' not in args
    make_backups(tmp_path / 'backups', 15)
    args[args.index('--state') + 1] = str(tmp_path)
    result = subprocess.run([sys.executable, '-S', *args[1:]], cwd=tmp_path, capture_output=True, text=True, check=True,
                            env={'PATH': os.defpath, 'PYTHONPATH': str(ROOT / 'src')})
    assert json.loads(result.stdout)['removable'] == ['20261201T000000000000Z']
    assert len(list((tmp_path / 'backups').iterdir())) == 15


@pytest.mark.parametrize('audience', ['pm_only', 'public', 'unknown'])
def test_recommend_keeps_pm_channel_excerpts_out_of_public_answers(monkeypatch, audience):
    def discord(channel):
        return f'https://discord.com/channels/{access.GUILD_ID}/{channel}/1'
    def row(name, kind, url, **extra):
        return {'title': name, 'kind': kind, 'url': url, 'content': name, 'note': name} | extra
    documents = [row('secret', 'discord', discord(999)), row('here', 'discord', discord(456)),
                 row('figma', 'figma', 'https://www.figma.com/design/x'),
                 row('api', 'notion', 'https://www.notion.so/x', source_mode='notion_api', visibility='pm_only'),
                 row('site', 'notion', 'https://www.notion.so/y'), row('pr', 'github', 'https://github.com/x')]
    items = [row('secret', 'task', discord(999)), row('here', 'task', discord(456)), row('manual', 'task', '')]
    snapshot = {'observed_at': 'now', 'items': items, 'proposals': items, 'documents': documents}
    def context():
        if audience == 'unknown':
            raise RuntimeError('no session')
        return {'chat_id': '456', 'thread_id': '', 'actor_id': '123'}
    def delivery(ctx, get):
        if audience != 'pm_only':
            raise access.AccessDenied('public')
    monkeypatch.setattr(meeting, 'recent_minutes', lambda limit: [])
    monkeypatch.setattr(meeting, 'session_context', context)
    monkeypatch.setattr(notion_snapshot, 'private_delivery', delivery)
    result = invoke({'op': 'recommend'}, runner=lambda *a, **k: SimpleNamespace(
        returncode=0, stdout=json.dumps({'ok': True, 'result': snapshot})))['result']
    titles = {key: [r['title'] for r in result[key]] for key in ('documents', 'items', 'pending_proposals')}
    if audience == 'pm_only':
        assert len(titles['documents']) == 6 and len(titles['items']) == 3
        api = next(r for r in result['documents'] if r['title'] == 'api')
        assert (api['visibility'], api['source_mode']) == ('pm_only', 'notion_api')
        filtered = access.filter_evidence({'result': result}, frozenset(), '123', get=lambda path: {})
        assert 'api' not in [r['title'] for r in filtered['result']['documents']]
    else:
        here = ['here'] if audience == 'public' else []
        assert titles == {'documents': here + ['site', 'pr'], 'items': here + ['manual'],
                          'pending_proposals': here + ['manual']}


def test_scheduled_advice_ignores_only_its_own_earlier_posts():
    rows = [{'id': str(n), 'channel_id': '456', 'content': text, 'author': {'id': '9', 'bot': bot}} for n, (text, bot) in
            enumerate([('**이번 주 추천**\n\n**1. 합동 QA**', True), ('**회의록** 결정 사항', True), ('**이번 주 추천** 좋네요', False)], 1)]
    workspace = SimpleNamespace(search_documents=lambda *args: [])
    def contents(mode):
        config = {'mode': mode, 'channel_id': '456', 'content': '이번 주 추천'}
        return [r['content'] for r in schedules.evidence(config, workspace, lambda path: rows)]
    assert contents('advice') == [rows[1]['content'], rows[2]['content']]
    assert len(contents('agenda')) == 3


def test_schedule_guide_states_the_enforced_advice_limit(monkeypatch):
    monkeypatch.setattr(schedules, 'reminder_config', lambda data, targets, clock: {'content': data['content']})
    assert schedules.advice_config({'mode': 'advice', 'content': '가' * 200}, None, 0)['mode'] == 'advice'
    with pytest.raises(ValueError):
        schedules.advice_config({'mode': 'advice', 'content': '가' * 201}, None, 0)
    assert '초점을 200자 이내' in guide.TOPICS['schedule']
