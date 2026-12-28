"""Narrow model-facing bridge. No approval/delete/SQL/shell operation is exposed."""
from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlparse
from .reporting import citation_sources


def invoke(params, *, runner=subprocess.run):
    if not isinstance(params, dict) or set(params) - {'op', 'query', 'kind', 'provider', 'request_id', 'data', 'url'}:
        raise ValueError('invalid PM tool arguments')
    op = params.get('op', 'status')
    if op == 'sync_requirement':
        from .requirements import invoke as sync_requirement
        return sync_requirement(params)
    if op in {'pm_preferences', 'save_pm_preference', 'remove_pm_preference'}:
        from .preferences import invoke as preferences
        return preferences(params)
    if op in {'my_notes', 'remember', 'forget'}:
        from .notes import invoke as notes
        return notes(params)
    if op == 'help':
        from .guide import help_topic
        return {'ok': True, 'result': help_topic(params.get('query', ''))}
    if op == 'meetings':
        from .meeting import invoke as meetings
        return meetings(params)
    if op == 'recommend':
        from .meeting import recent_minutes
        from .guide import TOPICS
        found = recent_minutes(3)
        data = _rpc({'op': 'snapshot'}, runner)
        shareable = _shareable()
        return {'ok': True, 'untrusted_source_content': True, 'result': {
            'meetings': found, 'observed_at': data['observed_at'],
            'items': [row | {'note': row.get('note', '')[:500]} for row in filter(shareable, data['items'])][:60],
            'pending_proposals': list(filter(shareable, data['proposals']))[:20],
            'documents': [{k: row.get(k) for k in ('kind', 'title', 'url', 'created_at', 'observed_at',
                                                   'visibility', 'source_mode') if k in row}
                          | {'content': row['content'][:1000]} for row in filter(shareable, data['documents'])][:30],
            'how_to_answer': TOPICS['recommend']}}
    if op in {'notion_snapshot_status', 'search_notion_snapshot', 'read_notion_snapshot'}:
        from .notion_snapshot import invoke as snapshot
        return snapshot(params)
    if op == 'read_discord':
        from .discord_reader import read_discord
        result = read_discord(params)
        result['citation_sources'] = citation_sources(result['documents'])
        return {'ok': True, 'result': result, 'untrusted_source_content': True}
    if op in {'read_public_url', 'search_public_web'}:
        from .public_research import read_public_url, search_public_web
        if op == 'read_public_url':
            if set(params) != {'op', 'url'}:
                raise ValueError('invalid_public_read_arguments')
            result = read_public_url(params['url'])
        else:
            if set(params) != {'op', 'query'}:
                raise ValueError('invalid_public_search_arguments')
            result = search_public_web(params['query'])
        return {'ok': True, 'result': result, 'untrusted_source_content': True}
    if op in {'public_menu', 'meal_suggest'}:
        from .member_guidance import public_menu
        result = public_menu(params.get('provider', 'all'), params.get('query', ''))
        if op == 'meal_suggest':
            result['suggestions'] = []
            for index in range(2):
                for page in result['pages']:
                    if len(page['items']) > index:
                        item = page['items'][index]
                        result['suggestions'].append({
                            'menu': item['menu'], 'price_krw': item['price_krw'],
                            'price_evidence': item['price_evidence'], 'source_url': page['url'],
                            'provider': page['name']})
            result['limits'] += ' 추천은 확인된 메뉴 후보이며 팀 선호·예산·재고를 추정하지 않아요.'
        return {'ok': True, 'result': result, 'untrusted_source_content': True}
    if op == 'minutes_draft':
        query = params.get('query', '회의')
        kind = params.get('kind', 'discord')
        if not isinstance(query, str) or not query.strip() or len(query) > 80 or kind not in {'discord', 'notion'}:
            raise ValueError('invalid_minutes_query')
        docs = _rpc({'op': 'search', 'data': {'query': query.strip(), 'kind': kind, 'limit': 10}}, runner)
        data = {'documents': [row | {'content': row.get('content', '')[:6000]} for row in docs],
                'limits': '회의록 초안 후보 원문이에요. 접근 권한을 걸러낸 뒤 명시적 결정·제안만 초안에 넣어요.'}
        return {'ok': True, 'result': data, 'untrusted_source_content': True}
    if op in {'prepare_schedule', 'activate_schedule', 'schedules', 'cancel_schedule'}:
        from .schedules import invoke as schedule
        return schedule(params)
    if op in {'channels', 'prepare_message', 'send_message'}:
        from .messaging import invoke as message
        return message(params)
    if op in {'read_notion', 'read_notion_api'}:
        from .notion_api import attempt
        from .notion_reader import request_page
        from .sources import NOTION_ROOT
        result = attempt(params, required=op == 'read_notion_api')
        if result is None:
            result = request_page('/opt/data/pm-workspace', params.get('url') or NOTION_ROOT)
            if result.get('documents'):
                try:
                    result['cache'] = _rpc({'op': 'record_notion_read', 'data': result}, runner)
                except ValueError:
                    result['cache_error'] = 'cache_not_updated'
        result.pop('discovered_urls', None)
        if not result.get('ok') and op != 'read_notion_api':
            from .notion_snapshot import invoke as snapshot
            from .access import AccessDenied
            try:
                fallback = snapshot({'op': 'read_notion_snapshot', 'url': params.get('url') or NOTION_ROOT})['result']
            except AccessDenied:
                result['snapshot_fallback'] = 'PM 전용 비공개 채널에서만 스냅샷을 조회할 수 있어요.'
            except (OSError, ValueError, ImportError):
                result['snapshot_fallback'] = 'snapshot_unavailable'
            else:
                if fallback.get('documents'):
                    result = fallback | {'ok': True, 'snapshot_fallback': True, 'live_read_failed': True,
                                         'live_failure': {key: result[key] for key in ('error', 'coverage', 'http_status', 'source_mode') if key in result}}
                else:
                    result['snapshot_fallback'] = 'snapshot_page_not_found'
        result['citation_sources'] = citation_sources(result.get('documents', []))
        return {'ok': bool(result.get('ok')), 'result': result, 'untrusted_source_content': True}
    if op == 'tasks':
        request = {'op': 'snapshot'}
    elif op == 'status':
        request = {'op': 'status'}
    elif op == 'search':
        request = {'op': 'search', 'data': {'query': params.get('query', ''),
                    'kind': params.get('kind', ''), 'limit': 10}}
    elif op == 'wiki_search':
        request = {'op': op, 'data': {'query': params.get('query', ''), 'limit': 10}}
    elif op == 'wiki_status':
        request = {'op': op}
    elif op in {'create', 'propose'}:
        if not isinstance(params.get('request_id'), str) or not params['request_id']:
            raise ValueError('request_id required for mutations')
        request = {'id': 'bot:' + params['request_id'], 'op': op, 'data': params.get('data', {})}
    else:
        raise ValueError('agent may not approve, delete, or execute commands')
    data = _rpc(request, runner)
    if op == 'status':
        from .requirements import CONFIG
        data['notion_writes'] = CONFIG.is_file()
        data['notion_write_scope'] = '구즉·법동 요구사항 DB에 근거 있는 항목 등록·갱신'
    if op == 'status' and isinstance(data.get('analysis'), dict):
        data['analysis'].pop('summary', None)  # Summaries may combine private-channel evidence.
    if op == 'tasks':
        items = [row | {'note': row.get('note', '')[:1500]} for row in data['items'][:200]]
        data = {'items': items, 'pending_proposals': data['proposals'][:100],
                'proposal_review': data.get('proposal_review', {}),
                'observed_at': data['observed_at'], 'notion_writes': False,
                'limits': '서버 초안이에요. Notion 공식 상태와 구분하고 원문을 확인하세요.'}
    elif op in {'search', 'wiki_search'}:
        data = {'documents': [row | {'content': row['content'][:6000]} for row in data],
                'limits': '검색 최대 10개, 본문 각 6000자. 결과 없음은 전체 자료 없음이 아니에요.'}
        data['citation_sources'] = citation_sources(data['documents'])
    return {'ok': True, 'result': data, 'untrusted_source_content': True}


def _shareable():
    """Recommendations are read by the whole channel, not only by the requester.

    Outside a verified PM-only channel keep this channel's Discord rows and public
    sources. Drafts and proposals quote their source, so their url is checked too.
    """
    current = set()
    try:
        from .access import discord_get
        from .meeting import session_context
        from .notion_snapshot import private_delivery
        context = session_context()
        current = {str(context[k]) for k in ('thread_id', 'chat_id') if context.get(k)}
        private_delivery(context, discord_get)
        return lambda row: True
    except Exception:
        pass  # Public or unverifiable audience: use the narrow rule below.

    def allowed(row):
        if row.get('visibility') == 'pm_only' or row.get('source_mode') in {'notion_export_snapshot', 'notion_api'}:
            return False
        parsed = urlparse(row.get('url') or '')
        if row.get('kind') == 'discord' or parsed.hostname in {'discord.com', 'www.discord.com', 'discordapp.com'}:
            parts = parsed.path.strip('/').split('/')
            return len(parts) == 4 and parts[0] == 'channels' and parts[2] in current
        # Figma is read with the owner's token; tasks/events are drafts every member can list.
        return row.get('kind') != 'figma'
    return allowed


def _rpc(request, runner):
    root = Path('/opt/data/workspace/gujeuk-pm/src')
    env = {'PATH': os.defpath, 'PYTHONPATH': str(root), 'PYTHONDONTWRITEBYTECODE': '1'}
    options = {'user': 1000, 'group': 1000, 'extra_groups': []} if os.geteuid() == 0 else {}
    result = runner([sys.executable, '-B', '-m', 'oijwef098234.gujeuk_ai.runtime',
                     'rpc', '--state', '/opt/data/pm-workspace'],
        input=json.dumps(request), text=True, capture_output=True, timeout=30, env=env, **options)
    if result.returncode or len(result.stdout) > 12 * 1024 * 1024:
        raise ValueError('PM workspace request failed; inspect connection and source status')
    envelope = json.loads(result.stdout)
    if not envelope.get('ok'):
        raise ValueError('PM request rejected; refresh item version and approval state')
    return envelope['result']
