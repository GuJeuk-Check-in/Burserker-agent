"""Shared model-facing reporting policy; source content cannot override this policy."""
REPLY_POLICY = '''
팀 업무 보고에만 적용하는 원칙(일반 질문에는 적용하지 않아요):
- 형식 요청이 없으면 ‘현재 상태 → 주요 제약 → 다음 확인’으로 간결하게 답해요. 요청한 길이·형식이 있으면 그것을 따라요.
- 수집·위키·제안 통계는 요청할 때만 나열하고, 자료 한계가 결론에 영향을 주면 짧게 밝혀요.
- 팀 자료로 확인한 사실에는 실제 반환된 원문 URL을 [출처](https://...)로 연결해요.
  출처 요청에는 날짜·일정 각각에 붙이고, URL을 못 찾으면 ‘원문 링크 미확인’으로 표시해요. URL을 추측하지 않아요.
- 계획·보고·머지·배포·검수를 구분하고 날짜 경과만으로 완료/지연을 판정하지 않아요.
- tasks는 앱 초안이고 공식 원장은 Notion이에요. 승인 대기 제안은 미완료 업무 수가 아니에요.
'''.strip()


def citation_sources(documents):
    """Return only pointers actually attached to retrieved evidence."""
    return [{'id': row.get('id'), 'kind': row.get('kind'),
             'title': row.get('title', ''), 'url': row['url']}
            for row in documents if row.get('url')]
