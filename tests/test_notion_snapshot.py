"""Only synthetic exports/fake Discord. No real Downloads, network or gateway process."""
import json
import unicodedata
import pytest
from test_discord_messaging import Discord
from oijwef098234.gujeuk_ai import notion_snapshot as n, bridge, notion_reader
from oijwef098234.gujeuk_ai.access import AccessDenied, GUILD_ID, PM_ROLE_IDS, filter_evidence

PAGE = 'a'*32
OTHER = 'b'*32
CONTEXT = {'platform': 'discord', 'scope_id': GUILD_ID, 'actor_id': '123', 'chat_id': '456', 'thread_id': ''}


@pytest.fixture
def snapshot(tmp_path):
    root = tmp_path/'export'
    root.mkdir()
    (root/f'설치 계획 {PAGE}.md').write_text('# 설치 계획\n\nDate: 2026년 12월 1일\n\n법동 설치 점검을 해요.\n[확인](자료%20'+OTHER+'.md)\n![사진](image.png)')
    path = tmp_path/'stage'/'snapshot.json'
    n.prepare(root, path, '2026-12-01', approved_pm_only=True)
    fake = Discord()
    fake.channels['456']['permission_overwrites'] = [
        {'id': GUILD_ID, 'type': 0, 'allow': '0', 'deny': str(1 << 10)},
        *[{'id': role, 'type': 0, 'allow': str(1 << 10), 'deny': '0'} for role in PM_ROLE_IDS],
    ]
    return root, path, fake


def test_snapshot_provenance_query_and_page_read(snapshot):
    root, path, fake = snapshot
    store = n.Snapshot(path)
    result = store.search('법동 설치')
    assert result['snapshot_as_of'] == '2026-12-01' and result['visibility'] == 'pm_only'
    assert result['source_mode'] == 'notion_export_snapshot'
    doc = result['documents'][0]
    assert doc['link_verified_live'] is False
    assert f'https://www.notion.so/{OTHER}' in doc['content']
    assert 'image.png' not in doc['content']
    assert store.read(PAGE)['documents'][0]['title'] == '설치 계획'
    assert (path.stat().st_mode & 0o777) == 0o600
    assert (path.parent.stat().st_mode & 0o777) == 0o700
    assert store.search('없는자료')['documents'] == []
    result = n.invoke({'op': 'search_notion_snapshot', 'query': '설치'}, context=CONTEXT, get=fake.get, path=path)
    assert result['ok'] and result['result']['documents']
    assert not fake.calls


def test_no_approval_no_snapshot(tmp_path):
    root = tmp_path/'export'; root.mkdir()
    with pytest.raises(n.SnapshotError, match='approval'):
        n.prepare(root, tmp_path/'private'/'data.json', '2026-12-01')
    assert not (tmp_path/'private').exists()


def test_macos_decomposed_korean_filename_preserves_full_title(tmp_path):
    root = tmp_path/'export'; root.mkdir()
    title = '청소년 문화의 집 서비스'
    filename = unicodedata.normalize('NFD', title) + f' {PAGE}.md'
    (root/filename).write_text('# ' + title + '\n\n팀 업무 자료예요.')
    path = tmp_path/'private'/'snapshot.json'
    n.prepare(root, path, '2026-12-01', approved_pm_only=True)
    assert n.Snapshot(path).read(PAGE)['documents'][0]['title'] == title


def test_sensitive_paths_never_read_and_csv_fields_removed(snapshot, monkeypatch, tmp_path):
    root, _, _ = snapshot
    key = root/'server.key'
    key.write_text('MUST NOT READ')
    env = root/f'env {OTHER}.md'
    env.write_text('MUST NOT READ')
    member = root/f'멤버 소개 {"c"*32}.md'
    member.write_text('MUST NOT READ')
    secret_doc = root/f'예시 {"d"*32}.md'
    secret_doc.write_text('sample contact: private' + '@' + 'example.org')
    csv_page = root/f'일정 {"e"*32}_all.csv'
    csv_page.write_text('Task,Date,email,password\n설치,2026-12-01,private'+'@'+'example.org,synthetic-only\n')
    csv_page.with_name(csv_page.name.replace('_all','')).write_text('Task\n중복 보기\n')
    original = type(root).read_bytes
    def read(path):
        assert path not in {key, env, member}
        return original(path)
    monkeypatch.setattr(type(root), 'read_bytes', read)
    path = tmp_path/'filtered'/'data.json'
    report = n.prepare(root, path, '2026-12-01', approved_pm_only=True)
    raw = path.read_text()
    assert 'private'+'@'+'example.org' not in raw and 'synthetic-only' not in raw
    assert 'MUST NOT READ' not in raw
    assert report['excluded']['private_or_credential_path'] == 2
    assert report['excluded']['sensitive_content'] == 1
    assert report['excluded']['duplicate_csv_view'] == 1
    assert 'Date: 2026-12-01' in n.Snapshot(path).read('e'*32)['documents'][0]['content']


@pytest.mark.parametrize('bad', ['not_pm', 'public_channel', 'other_role', 'member_grant', 'dm', 'other_guild'])
def test_denied_before_reading_snapshot(snapshot, monkeypatch, bad):
    _, path, fake = snapshot
    context = dict(CONTEXT)
    if bad == 'not_pm':
        fake.members['123']['roles'] = []
    elif bad == 'public_channel':
        fake.channels['456']['permission_overwrites'] = []
    elif bad == 'other_role':
        fake.channels['456']['permission_overwrites'].append({'id': '555', 'type': 0, 'allow': str(1 << 10), 'deny': '0'})
    elif bad == 'member_grant':
        fake.members['111'] = {'user': {'id': '111'}, 'roles': []}
        fake.channels['456']['permission_overwrites'].append({'id': '111', 'type': 1, 'allow': str(1 << 10), 'deny': '0'})
    elif bad == 'dm':
        context['scope_id'] = ''
    else:
        fake.channels['456']['guild_id'] = '99999'
    def no_file(*args):
        raise AssertionError('unauthorized source file read')
    monkeypatch.setattr(n, 'Snapshot', no_file)
    with pytest.raises(AccessDenied):
        n.invoke({'op': 'notion_snapshot_status'}, context=context, get=fake.get, path=path)


def test_thread_inherits_private_parent_and_role_revoke(snapshot):
    _, path, fake = snapshot
    context = CONTEXT | {'thread_id': '321'}
    result = n.invoke({'op': 'read_notion_snapshot', 'url': f'https://www.notion.so/{PAGE}'}, context=context, get=fake.get, path=path)
    assert result['result']['documents']
    fake.members['123']['roles'] = []
    with pytest.raises(AccessDenied):
        n.invoke({'op': 'notion_snapshot_status'}, context=context, get=fake.get, path=path)


def test_fallback_on_live_failure_is_not_merged_into_shared_cache(snapshot, monkeypatch):
    _, path, fake = snapshot
    actual = n.invoke
    monkeypatch.setattr(n, 'invoke', lambda params: actual(params, context=CONTEXT, get=fake.get, path=path))
    monkeypatch.setattr(notion_reader, 'request_page', lambda *a: {'ok': False, 'error': 'reader_cooldown', 'documents': [], 'coverage': {'issues': [{'status': 429}]}})
    monkeypatch.setattr(bridge, '_rpc', lambda *a: pytest.fail('private snapshot must never enter shared cache'))
    result = bridge.invoke({'op': 'read_notion', 'url': f'https://magical-sovereign-7b8.notion.site/{PAGE}'})
    assert result['ok'] and result['result']['snapshot_fallback']
    assert result['result']['live_read_failed'] and result['result']['snapshot_as_of'] == '2026-12-01'
    assert result['result']['live_failure']['error'] == 'reader_cooldown'
    assert result['result']['documents']


def test_public_channel_cannot_get_private_fallback(snapshot, monkeypatch):
    _, path, fake = snapshot
    fake.channels['456']['permission_overwrites'] = []
    actual = n.invoke
    monkeypatch.setattr(n, 'invoke', lambda params: actual(params, context=CONTEXT, get=fake.get, path=path))
    monkeypatch.setattr(notion_reader, 'request_page', lambda *a: {'ok': False, 'error': 'reader_timeout', 'documents': []})
    result = bridge.invoke({'op': 'read_notion', 'url': f'https://magical-sovereign-7b8.notion.site/{PAGE}'})
    assert not result['ok'] and not result['result']['documents']


def test_long_document_search_shows_match_and_continuation(snapshot, tmp_path):
    root, _, _ = snapshot
    (root/f'긴 문서 {OTHER}.md').write_text('# 긴 문서\n' + '일반 내용 '*3000 + '특이한검색어 설치준비 ' + '후속 '*3000)
    path = tmp_path/'long'/'data.json'
    n.prepare(root, path, '2026-12-01', approved_pm_only=True)
    result = n.Snapshot(path).search('특이한검색어')
    doc = result['documents'][0]
    assert doc['offset'] > 0 and '특이한검색어' in doc['content']
    assert doc['content_truncated'] and len(doc['content']) <= 6000
    assert n.Snapshot(path).read(OTHER, doc['offset'] + 6000)['documents'][0]['content']


def test_pm_only_documents_defensively_hidden_from_shared_evidence():
    result = {'result': {'documents': [{'source_mode': 'notion_export_snapshot', 'url': f'https://www.notion.so/{PAGE}'}]}}
    assert filter_evidence(result, frozenset(), '123', get=lambda p: pytest.fail('not needed'))['result']['documents'] == []


def test_source_symlink_and_output_inside_export_rejected(snapshot, tmp_path):
    root, _, _ = snapshot
    with pytest.raises(n.SnapshotError):
        n.prepare(root, root/'bad.json', '2026-12-01', approved_pm_only=True)
    link = tmp_path/'linked'; link.symlink_to(root)
    with pytest.raises(n.SnapshotError):
        n.prepare(link, tmp_path/'other'/'data.json', '2026-12-01', approved_pm_only=True)


@pytest.mark.parametrize('params', [
    {'op': 'read_notion_snapshot', 'url': 'file:///etc/passwd'},
    {'op': 'read_notion_snapshot', 'url': f'https://evil.example/{PAGE}'},
    {'op': 'read_notion_snapshot', 'data': {'page_id': PAGE, 'offset': -1}},
    {'op': 'search_notion_snapshot', 'query': ''},
    {'op': 'notion_snapshot_status', 'data': {'path': '/etc/passwd'}},
])
def test_invalid_fields(snapshot, params):
    _, path, fake = snapshot
    with pytest.raises(ValueError):
        n.invoke(params, context=CONTEXT, get=fake.get, path=path)
