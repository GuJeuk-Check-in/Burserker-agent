"""Synthetic official API responses only; no real tokens, Notion or Discord."""
import io
import json
from urllib.error import HTTPError
import pytest
from test_notion_snapshot import snapshot, CONTEXT
from oijwef098234.gujeuk_ai import notion_api as n, bridge, notion_reader
from oijwef098234.gujeuk_ai.access import AccessDenied, filter_evidence

CHILD = 'b'*32
DB = 'c'*32


def resource(ident, title='설치 계획', parent=None, kind='page'):
    result = {'object': kind, 'id': ident, 'parent': parent or {'page_id': n.ROOT_ID},
              'properties': {'제목': {'type': 'title', 'title': [{'plain_text': title}]},
                             '상태': {'type': 'status', 'status': {'name': '진행 중'}}}}
    if kind == 'database':
        result['title'] = [{'plain_text': title}]
    return result


def client(routes):
    c = n.Client('synthetic', pause=lambda _: None)
    c.resources[n.ROOT_ID] = resource(n.ROOT_ID, '팀 홈', {'workspace': True})
    c.calls_seen = []
    def call(endpoint, data=None):
        c.calls_seen.append((endpoint, data))
        value = routes[endpoint]
        if isinstance(value, Exception):
            raise value
        return value
    c.call = call
    return c


def paragraph(text='실제 테스트 본문', **extra):
    return {'type': 'paragraph', 'paragraph': {'rich_text': [{'plain_text': text}]}, **extra}


def test_read_root_links_nested_and_live_provenance():
    c = client({'blocks/'+n.ROOT_ID+'/children?page_size=100': {'results': [
        paragraph(), {'type':'child_page','id':CHILD,'child_page':{'title':'설치 명세'}},
        {'type':'child_page','id':DB,'child_page':{'title':'.env'}},
        {'type':'link_to_page','link_to_page':{'page_id':CHILD}},
        paragraph('하위',id=CHILD,has_children=True)], 'has_more':False},
        'blocks/'+CHILD+'/children?page_size=100':{'results':[paragraph('중첩 본문')], 'has_more':True}})
    r = n.read_page(client=c)
    assert r['ok'] and r['source_mode']=='notion_api'
    assert '중첩 본문' in r['documents'][0]['content']
    assert r['documents'][0]['links'][0]['url'].endswith(CHILD)
    assert all(not link['url'].endswith(DB) for link in r['documents'][0]['links'])
    assert not r['complete'] and r['visibility']=='pm_only'


@pytest.mark.parametrize('page_status',[400,404])
@pytest.mark.parametrize('cursor',[CHILD,'opaque:cursor/with+padding==','{"next":"opaque cursor"}'])
def test_database_scope_query_dates_and_continuation(page_status,cursor):
    row = resource(CHILD)
    row['properties']['기한']={'type':'date','date':{'start':'2026-12-01','end':None}}
    row['properties']['email']={'type':'rich_text','rich_text':[{'plain_text':'private personal field'}]}
    database=resource(DB,'일',kind='database')
    database['properties']={'태그':{'type':'multi_select','multi_select':{'options':[{'name':'개발'}]}},
                            '제목':{'type':'title','title':{}}}
    c = client({'pages/'+DB:n.APIError('not_found',page_status),
        'databases/'+DB:database,
        'databases/'+DB+'/query':{'results':[row], 'has_more':True,'next_cursor':cursor}})
    r=n.read_page('https://www.notion.so/'+DB,client=c,cursor=cursor)
    assert r['ok'] and r['next_cursor']==cursor and not r['complete']
    assert '2026-12-01' in r['documents'][0]['content']
    assert 'private personal' not in r['documents'][0]['content']
    assert c.calls_seen[-1][1]=={'page_size':25,'start_cursor':cursor}


def test_outside_root_denied_before_body():
    c=client({'pages/'+CHILD:resource(CHILD,parent={'workspace':True})})
    r=n.read_page('https://www.notion.so/'+CHILD,client=c)
    assert not r['ok'] and r['error']=='notion_api_outside_team_root'
    assert len(c.calls_seen)==1


def test_block_parent_columns_reach_root_before_reading_body():
    first,second='d'*32,'e'*32
    c=client({'pages/'+CHILD:resource(CHILD,parent={'type':'block_id','block_id':first}),
        'blocks/'+first:{'object':'block','id':first,'type':'column','parent':{'block_id':second}},
        'blocks/'+second:{'object':'block','id':second,'type':'column_list','parent':{'page_id':n.ROOT_ID}},
        'blocks/'+CHILD+'/children?page_size=100':{'results':[paragraph()]}})
    r=n.read_page('https://www.notion.so/'+CHILD,client=c)
    assert r['ok']
    assert [endpoint for endpoint,_ in c.calls_seen]==['pages/'+CHILD,'blocks/'+first,
        'blocks/'+second,'blocks/'+CHILD+'/children?page_size=100']


@pytest.mark.parametrize('case',['outside','cycle','archived','sensitive'])
def test_block_parent_denial_never_reads_body(case):
    parent='d'*32
    block={'object':'block','id':parent,'type':'column','parent':{'workspace':True}}
    if case=='cycle':block['parent']={'block_id':parent}
    if case=='archived':block['archived']=True
    if case=='sensitive':
        block.update(type='child_page',child_page={'title':'.env'},parent={'page_id':n.ROOT_ID})
    c=client({'pages/'+CHILD:resource(CHILD,parent={'block_id':parent}),'blocks/'+parent:block})
    r=n.read_page('https://www.notion.so/'+CHILD,client=c)
    assert not r['ok']
    assert all('/children' not in endpoint for endpoint,_ in c.calls_seen)


@pytest.mark.parametrize('status',[400,401,403,404,429,500])
def test_api_error_sanitized_and_no_automatic_retry(status):
    calls=[]
    def fail(request,**kwargs):
        calls.append(request)
        raise HTTPError(request.full_url,status,'private response',{},io.BytesIO(b'private secret body'))
    c=n.Client('synthetic',opener=fail,pause=lambda _:None)
    r=n.read_page(client=c)
    assert not r['ok'] and r['http_status']==status
    assert 'private' not in json.dumps(r)
    assert len(calls)==(2 if status in {400,404} else 1)


def test_only_fixed_api_host_and_read_only_database_query():
    c=n.Client('synthetic',pause=lambda _:None)
    with pytest.raises(n.APIError):c.call('https://evil.test')
    with pytest.raises(n.APIError):c.call('pages/'+CHILD,{'properties':{}})
    with pytest.raises(n.APIError):n.NoRedirect().redirect_request(None,None,None,None,None,None)
    with pytest.raises(ValueError):n.read_page('https://evil.test/'+CHILD,client=c)


def test_secret_file_permissions_symlink_and_missing(tmp_path):
    p=tmp_path/'token';p.write_text('ntn_'+'x'*40);p.chmod(0o600)
    assert n.load_token(p).startswith('ntn_')
    p.chmod(0o644)
    with pytest.raises(n.APIError):n.load_token(p)
    link=tmp_path/'link';link.symlink_to(p)
    with pytest.raises(n.APIError):n.load_token(link)
    assert n.read_page(token_file=tmp_path/'absent')['error']=='notion_token_not_configured'


def test_sensitive_content_not_returned():
    c=client({'blocks/'+n.ROOT_ID+'/children?page_size=100':{'results':[paragraph('ntn_'+'x'*40)]}})
    r=n.read_page(client=c)
    assert not r['ok'] and not r['documents'] and r['error']=='notion_api_sensitive_content_excluded'


def test_authorization_before_token_or_network(snapshot, monkeypatch):
    _,_,fake=snapshot
    fake.members['124']={'user':{'id':'124'},'roles':[]}
    monkeypatch.setattr(n,'read_page',lambda *a,**k:pytest.fail('must not open credential or call API'))
    for actor in ['124','123']:
        if actor=='123':fake.channels['456']['permission_overwrites']=[]
        with pytest.raises(AccessDenied):
            n.attempt({},context=CONTEXT|{'actor_id':actor},get=fake.get,required=True)
        assert n.attempt({},context=CONTEXT|{'actor_id':actor},get=fake.get) is None


def test_api_precedes_browser_and_never_shared_cache(monkeypatch):
    api={'ok':True,'source_mode':'notion_api','documents':[{'kind':'notion','url':'https://www.notion.so/'+n.ROOT_ID,'content':'API'}]}
    monkeypatch.setattr(n,'attempt',lambda *a,**k:api)
    monkeypatch.setattr(notion_reader,'request_page',lambda *a:pytest.fail('browser must not run'))
    monkeypatch.setattr(bridge,'_rpc',lambda *a:pytest.fail('private API cannot be cached in shared store'))
    assert bridge.invoke({'op':'read_notion'})['result']['source_mode']=='notion_api'
    assert not filter_evidence({'result':{'documents':[{'source_mode':'notion_api'}]}},frozenset(),'124')['result']['documents']


def test_api_failure_uses_dated_snapshot(snapshot, monkeypatch):
    _,path,fake=snapshot
    from oijwef098234.gujeuk_ai import notion_snapshot as s
    actual=s.invoke
    monkeypatch.setattr(n,'attempt',lambda *a,**k:{'ok':False,'documents':[],'source_mode':'notion_api','http_status':429,'error':'notion_api_http_error'})
    monkeypatch.setattr(s,'invoke',lambda p:actual(p,context=CONTEXT,get=fake.get,path=path))
    r=bridge.invoke({'op':'read_notion','url':'https://www.notion.so/'+'a'*32})['result']
    assert r['snapshot_as_of']=='2026-12-01' and r['live_failure']['http_status']==429
    assert r['snapshot_fallback'] and r['live_failure']['source_mode']=='notion_api'
