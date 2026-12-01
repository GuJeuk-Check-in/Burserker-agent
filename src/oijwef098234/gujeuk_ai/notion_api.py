"""Bounded official Notion reads. Credentials and private results never enter shared caches."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler

from .access import AccessDenied, authorize, discord_get
from .export_reconcile import SENSITIVE, CREDENTIAL_FIELD
from .notion_snapshot import PRIVATE_FIELD, PRIVATE_PATH, private_delivery
from .sources import NOTION_ROOT, notion_id, page_id, now

TOKEN_FILE = Path('/opt/data/pm-notion/token')
ROOT_ID = page_id(NOTION_ROOT)
MAX_BYTES = 1024 * 1024
TOKEN_SHAPE = re.compile(r'(?:ntn_|secret_)[A-Za-z0-9_-]{20,200}')


class APIError(ValueError):
    def __init__(self, code, status=0):
        super().__init__(code)
        self.code, self.status = code, status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise APIError('notion_api_redirect_refused')


def load_token(path=TOKEN_FILE):
    path = Path(path)
    if path.is_symlink() or any(p.is_symlink() for p in path.parents):
        raise APIError('notion_token_unsafe_path')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > 256:
            raise APIError('notion_token_unsafe_permissions')
        token = os.read(fd, 257).decode().strip()
    finally:
        os.close(fd)
    if not TOKEN_SHAPE.fullmatch(token):
        raise APIError('notion_token_invalid_format')
    return token


class Client:
    def __init__(self, token, *, opener=None, pause=time.sleep, clock=time.monotonic):
        self.token = token
        self.opener = opener or build_opener(NoRedirect()).open
        self.pause, self.clock = pause, clock
        self.deadline, self.next_request, self.calls = clock() + 30, 0, 0
        self.resources = {}

    def call(self, endpoint, data=None):
        if not re.fullmatch(r'(?:pages/[a-f0-9]{32}|databases/[a-f0-9]{32}(?:/query)?|blocks/[a-f0-9]{32}(?:/children\?page_size=100)?)', endpoint):
            raise APIError('notion_api_invalid_endpoint')
        if data is not None and not endpoint.endswith('/query'):
            raise APIError('notion_api_write_forbidden')
        if self.calls >= 32 or self.clock() >= self.deadline - 1:
            raise APIError('notion_api_budget_exhausted')
        self.pause(max(0, self.next_request - self.clock()))
        self.next_request = self.clock() + 0.36
        self.calls += 1
        request = Request('https://api.notion.com/v1/' + endpoint,
            data=json.dumps(data).encode() if data is not None else None,
            headers={'Authorization': 'Bearer ' + self.token, 'Notion-Version': '2022-06-28',
                     'Content-Type': 'application/json', 'User-Agent': 'gujeuk-pm'})
        try:
            with self.opener(request, timeout=min(8, max(1, self.deadline-self.clock()))) as response:
                raw = response.read(MAX_BYTES + 1)
                if len(raw) > MAX_BYTES:
                    raise APIError('notion_api_response_too_large')
                result = json.loads(raw)
                if not isinstance(result, dict):
                    raise APIError('notion_api_invalid_response')
                return result
        except HTTPError as error:
            # Never echo HTTP bodies, request headers, tokens or source content.
            raise APIError('notion_api_http_error', error.code) from None
        except APIError:
            raise
        except Exception:
            raise APIError('notion_api_request_failed') from None

    def resource(self, ident):
        if ident not in self.resources:
            try:
                result = self.call('pages/' + ident)
            except APIError as error:
                # Notion returns 400 (wrong object type) for database IDs on /pages.
                if error.status not in {400, 404}:
                    raise
                result = self.call('databases/' + ident)
            if result.get('object') not in {'page', 'database'} or result.get('archived') or result.get('in_trash'):
                raise APIError('notion_api_resource_unavailable')
            self.resources[ident] = result
        return self.resources[ident]

    def scoped(self, ident):
        current, visited, block_parent = ident, set(), False
        for _ in range(12):
            if current in visited:
                break
            visited.add(current)
            if block_parent and current != ROOT_ID:
                # Pages in columns/toggles have a block parent, not a page parent.
                # Walk metadata only; do not open bodies before proving ancestry.
                resource = self.call('blocks/' + current)
                if resource.get('object') != 'block' or resource.get('archived') or resource.get('in_trash'):
                    raise APIError('notion_api_resource_unavailable')
            else:
                resource = self.resource(current)
            title = title_of(resource)
            if PRIVATE_PATH.search(title) or PRIVATE_FIELD.search(title):
                raise APIError('notion_api_sensitive_resource_excluded')
            if current == ROOT_ID:
                return self.resource(ident)
            parent = resource.get('parent', {})
            current = notion_id(parent.get('page_id') or parent.get('database_id') or parent.get('block_id') or '')
            block_parent = bool(parent.get('block_id'))
            if not current:
                break
        raise APIError('notion_api_outside_team_root')


def rich(items):
    return ''.join(str(item.get('plain_text', item.get('text', {}).get('content', ''))) for item in items if isinstance(item, dict))[:24000]


def title_of(resource):
    if resource.get('object') == 'block':
        value = resource.get(resource.get('type'), {})
        return str(value.get('title', ''))[:500]
    if resource.get('object') == 'database':
        return rich(resource.get('title', []))[:500]
    return next((rich(value.get('title', []))[:500] for value in resource.get('properties', {}).values()
                 if isinstance(value, dict) and value.get('type') == 'title'), '')


def properties(resource):
    # A database's properties describe its schema, not row property values.
    if resource.get('object') == 'database':
        return title_of(resource)
    lines = []
    for key, value in resource.get('properties', {}).items():
        if PRIVATE_FIELD.search(key) or CREDENTIAL_FIELD.search(key) or not isinstance(value, dict):
            continue
        kind = value.get('type')
        content = ''
        if kind in {'title', 'rich_text'}:
            content = rich(value.get(kind, []))
        elif kind in {'status', 'select'}:
            content = (value.get(kind) or {}).get('name', '')
        elif kind == 'multi_select':
            content = ', '.join(str(v.get('name', '')) for v in value.get(kind, []))
        elif kind == 'date':
            date = value.get(kind) or {}
            content = str(date.get('start', '')) + (' ~ ' + str(date['end']) if date.get('end') else '')
        elif kind in {'checkbox', 'number'}:
            content = str(value.get(kind))
        if content:
            lines.append(str(key) + ': ' + content)
    return '\n'.join(lines)


def read_page(url=NOTION_ROOT, *, token_file=TOKEN_FILE, client=None, cursor=None):
    parsed = urlsplit(url)
    ident = page_id(url)
    if parsed.scheme != 'https' or parsed.netloc not in {urlsplit(NOTION_ROOT).netloc, 'www.notion.so', 'notion.so'} or not ident:
        raise ValueError('invalid_team_notion_url')
    # Notion cursors are opaque strings, not UUIDs. Pass through JSON, never URL/shell.
    if cursor is not None and (not isinstance(cursor, str) or not cursor or len(cursor) > 4096
                               or any(ord(char) < 32 or ord(char) == 127 for char in cursor)):
        raise ValueError('invalid_notion_cursor')
    try:
        client = client or Client(load_token(token_file))
        resource = client.scoped(ident)
        lines, links, incomplete = [properties(resource)], [], False
        next_cursor = None
        if resource['object'] == 'database':
            payload: dict[str, object] = {'page_size': 25}
            if cursor:
                payload['start_cursor'] = cursor
            rows = client.call('databases/' + ident + '/query', payload)
            for row in rows.get('results', [])[:25]:
                title, body = title_of(row), properties(row)
                if PRIVATE_PATH.search(title) or PRIVATE_FIELD.search(title) or SENSITIVE.search(body):
                    incomplete = True
                    continue
                row_id = notion_id(row.get('id', ''))
                if row_id:
                    links.append({'url': 'https://www.notion.so/' + row_id, 'title': title})
                    lines.append(body)
            next_cursor = rows.get('next_cursor')
            incomplete |= bool(rows.get('has_more'))
        else:
            if cursor:
                raise ValueError('cursor_requires_database')
            queue, visited = [(ident, 0)], set()
            while queue and len(visited) < 12 and sum(map(len, lines)) < 18000:
                block_id, depth = queue.pop(0)
                if block_id in visited:
                    continue
                visited.add(block_id)
                blocks = client.call('blocks/' + block_id + '/children?page_size=100')
                incomplete |= bool(blocks.get('has_more'))
                for block in blocks.get('results', [])[:100]:
                    kind = block.get('type', '')
                    value = block.get(kind, {})
                    if kind in {'child_page', 'child_database'}:
                        child = notion_id(block.get('id', ''))
                        title = str(value.get('title', ''))[:500]
                        if child and not (PRIVATE_PATH.search(title) or PRIVATE_FIELD.search(title)):
                            links.append({'url': 'https://www.notion.so/' + child, 'title': title})
                        continue
                    if kind in {'image', 'file', 'pdf', 'video', 'audio', 'embed', 'bookmark', 'synced_block'}:
                        incomplete = True
                        continue
                    for item in value.get('rich_text', []):
                        link = item.get('text', {}).get('link') or {}
                        target = item.get('href') or link.get('url')
                        mention = item.get('mention', {}).get('page', {}).get('id')
                        if mention:
                            target = 'https://www.notion.so/' + (notion_id(mention) or '')
                        if target and urlsplit(target).netloc in {urlsplit(NOTION_ROOT).netloc, 'www.notion.so', 'notion.so'} and page_id(target):
                            links.append({'url': target, 'title': str(item.get('plain_text', ''))[:200]})
                    if kind == 'link_to_page':
                        child = notion_id(value.get('page_id') or value.get('database_id') or '')
                        if child:
                            links.append({'url': 'https://www.notion.so/' + child, 'title': '연결된 페이지'})
                    text = rich(value.get('rich_text', []))
                    if kind == 'table_row':
                        text = ' | '.join(rich(cell) for cell in value.get('cells', []))
                    if text:
                        lines.append(text)
                    if block.get('has_children'):
                        child = notion_id(block.get('id', ''))
                        if depth < 3 and child:
                            queue.append((child, depth+1))
                        else:
                            incomplete = True
            incomplete |= bool(queue)
        content = '\n\n'.join(lines)
        exposed = '\n'.join([content, title_of(resource)] + [str(link.get(key, '')) for link in links for key in ('title', 'url')])
        if SENSITIVE.search(exposed) or re.search(r'\b(?:ntn_|secret_)[A-Za-z0-9_-]{20,}', exposed):
            raise APIError('notion_api_sensitive_content_excluded')
        doc = {'id': ident, 'kind': 'notion', 'title': title_of(resource), 'url': 'https://www.notion.so/' + ident,
               'content': content[:18000], 'observed_at': now(), 'last_edited_time': resource.get('last_edited_time'),
               'source_mode': 'notion_api', 'visibility': 'pm_only', 'links': links[:100],
               'content_truncated': incomplete or len(content) > 18000}
        return {'ok': True, 'documents': [doc], 'source_mode': 'notion_api', 'visibility': 'pm_only',
                'checked': now(), 'next_cursor': next_cursor, 'complete': not doc['content_truncated'],
                'limits': '공식 Notion API로 이번 요청의 페이지/DB를 읽었어요. 전체 워크스페이스 수집이 아니에요. '
                          'DB는 최대 25행이며 next_cursor가 있으면 data={cursor:값}으로 이어 읽어요. '
                          '첨부·동기화 블록·민감 내용은 제외해요. links는 발견한 위치이며 아직 읽은 본문이 아니에요.'}
    except (APIError, FileNotFoundError) as error:
        return {'ok': False, 'source_mode': 'notion_api', 'documents': [],
                'error': getattr(error, 'code', 'notion_token_not_configured'), 'http_status': getattr(error, 'status', 0)}


def attempt(params, *, context=None, get=discord_get, token_file=TOKEN_FILE, required=False):
    try:
        if context is None:
            from gateway.session_context import get_session_env
            context = {key: get_session_env('HERMES_SESSION_' + key.upper())
                       for key in ('platform', 'scope_id', 'actor_id', 'chat_id', 'thread_id')}
        authorize('read_notion_api', platform=context['platform'], guild_id=context['scope_id'], actor_id=context['actor_id'], get=get)
        private_delivery(context, get)
    except (AccessDenied, ImportError):
        if required:
            raise AccessDenied('공식 API의 비공개 Notion 자료는 PM 전용 비공개 채널에서만 조회해요.') from None
        return None
    data = params.get('data', {})
    if not isinstance(data, dict) or set(data) - {'cursor'}:
        raise ValueError('invalid_notion_api_arguments')
    return read_page(params.get('url') or NOTION_ROOT, token_file=token_file, cursor=data.get('cursor'))
