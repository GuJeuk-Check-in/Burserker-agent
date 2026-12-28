"""Installed only into the approved Gujeuk server Hermes profile."""
import json
import sys


def register(ctx):
    path = '/opt/data/workspace/gujeuk-pm/src'
    if path not in sys.path:
        sys.path.insert(0, path)
    from oijwef098234.gujeuk_ai.guide import TOOL_DESCRIPTION
    from oijwef098234.gujeuk_ai.reporting import REPLY_POLICY
    from oijwef098234.gujeuk_ai.messaging import DeliveryError
    from oijwef098234.gujeuk_ai.access import AccessDenied
    from oijwef098234.gujeuk_ai.notion_api import APIError
    schema = {
        'name': 'gujeuk_pm',
        'description': TOOL_DESCRIPTION,
        'parameters': {
            'type': 'object', 'additionalProperties': False,
            'properties': {
                'op': {'type': 'string', 'enum': ['help', 'my_notes', 'remember', 'forget', 'meetings', 'recommend', 'sync_requirement', 'pm_preferences', 'save_pm_preference', 'remove_pm_preference', 'status', 'tasks', 'search', 'read_notion', 'read_notion_api', 'read_discord', 'notion_snapshot_status', 'search_notion_snapshot', 'read_notion_snapshot', 'wiki_search', 'wiki_status', 'public_menu', 'meal_suggest', 'minutes_draft', 'search_public_web', 'read_public_url', 'create', 'propose', 'channels', 'prepare_message', 'send_message', 'prepare_schedule', 'activate_schedule', 'schedules', 'cancel_schedule']},
                'url': {'type': 'string', 'description': '팀 Notion 공개 URL 또는 PM 전용 API 조회용 notion.so 페이지/DB URL, 구즉 메시지 링크 또는 공개 HTTPS URL'},
                'query': {'type': 'string', 'description': '검색어. op=help에서는 주제 이름'},
                'provider': {'type': 'string', 'enum': ['all', 'bbq', 'mcdonalds', 'bonif']},
                'kind': {'type': 'string', 'enum': ['', 'notion', 'discord', 'github', 'figma']},
                'request_id': {'type': 'string'},
                'data': {'type': 'object', 'additionalProperties': True},
            }, 'required': ['op'],
        },
    }

    def handle(params, **kwargs):
        del kwargs
        path = '/opt/data/workspace/gujeuk-pm/src'
        if path not in sys.path:
            sys.path.insert(0, path)
        try:
            from oijwef098234.gujeuk_ai.access import authorize_session, filter_session_evidence
            from oijwef098234.gujeuk_ai.bridge import invoke
            roles = authorize_session(params.get('op', 'status'))
            result = filter_session_evidence(invoke(params), roles)
            if params.get('op') == 'minutes_draft':
                from oijwef098234.gujeuk_ai.member_guidance import draft_minutes
                result['result'] = draft_minutes(result['result']['documents'])
            return json.dumps(result, ensure_ascii=False)
        except AccessDenied as error:
            return json.dumps({'ok': False, 'error': 'permission_denied', 'message': str(error)}, ensure_ascii=False)
        except PermissionError:
            return json.dumps({'ok': False, 'error': 'permission_denied',
                               'message': '업무 변경은 구즉 PM 또는 법동 PM 역할이 있는 분만 요청할 수 있어요. '
                                          '메시지 발송도 PM만 가능해요. 대상 채널 권한과 직접 입력한 발송 확인 문구도 확인해 주세요.'}, ensure_ascii=False)
        except DeliveryError as error:
            return json.dumps({'ok': False, 'error': error.code,
                               'message': '발송 상태를 확인해 주세요. 결과 불명확이면 재발송하지 말고 실제 게시 여부부터 확인해요.'}, ensure_ascii=False)
        except APIError as error:
            return json.dumps({'ok': False, 'error': error.code, 'http_status': error.status,
                               'message': 'Notion 요청 결과예요. 403이면 연결의 콘텐츠 추가·수정 권한과 DB 공유를 확인하세요.'}, ensure_ascii=False)
        except ValueError:
            return json.dumps({'ok': False, 'error': 'invalid_request',
                               'message': '입력·채널·초안 만료·발송 확인 상태를 확인해 주세요. 정확한 인자는 op=help와 주제로 확인해요.'}, ensure_ascii=False)
        except Exception as error:
            # Never echo raw documents, invalid user payloads or credentials as errors.
            return json.dumps({'ok': False, 'error': type(error).__name__,
                               'message': 'PM 조회에 실패했어요. 수집 상태와 항목 버전을 확인하세요.'}, ensure_ascii=False)

    schema['description'] += '\n' + REPLY_POLICY
    from oijwef098234.gujeuk_ai.notes import turn_context
    ctx.register_hook('pre_llm_call', turn_context)
    ctx.register_tool(name='gujeuk_pm', toolset='gujeuk_pm', schema=schema, handler=handle,
                      description=schema['description'])
