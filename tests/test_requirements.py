import pytest
from oijwef098234.gujeuk_ai import requirements as r

DB, MEETING, ROW = "a" * 32, "b" * 32, "c" * 32
BODY = "기관에서 방문 통계에 월별 필터를 추가해 달라고 요청했다."
ITEM = dict(title="월별 통계 필터", quote=BODY, priority="보통", status="시작 전")


def test_create_maps_institution_title_and_relates_verified_minutes(monkeypatch):
    calls = []
    monkeypatch.setattr(r, "send", lambda *args: calls.append(args) or {"id": ROW})
    assert r.apply_one(DB, "요구사항명", MEETING, BODY, ITEM, [], {}) == "created"
    method, endpoint, request = calls[0]
    assert (method, endpoint) == ("POST", "pages")
    assert request["parent"] == {"database_id": DB}
    assert request["properties"]["회의록"]["relation"] == [{"id": MEETING}]
    assert (
        request["properties"]["요구사항명"]["title"][0]["text"]["content"]
        == ITEM["title"]
    )


def test_unverified_completion_and_fabricated_quotes_cannot_write():
    for patch in [dict(status="완료"), dict(quote="새로운 기관 요구사항")]:
        with pytest.raises(ValueError):
            r.apply_one(DB, "이름", MEETING, BODY, ITEM | patch, [], {})


def test_existing_relation_preserved_and_status_not_downgraded(monkeypatch):
    row = {
        "id": ROW,
        "parent": {"database_id": DB},
        "properties": {
            "Status": {"status": {"name": "완료"}},
            "우선순위": {"select": {"name": "보통"}},
            "회의록": {"relation": [{"id": "d" * 32}]},
        },
    }

    class Client:
        def __init__(self, token):
            pass

        def resource(self, ident):
            return row

    monkeypatch.setattr(r, "Client", Client)
    monkeypatch.setattr(r, "load_token", lambda: "fake")
    calls = []
    monkeypatch.setattr(r, "send", lambda *args: calls.append(args))
    assert (
        r.apply_one(DB, "이름", MEETING, BODY, ITEM | {"existing_id": ROW}, [row], {})
        == "updated"
    )
    props = calls[0][2]["properties"]
    assert set(props) == {"회의록"}
    assert props["회의록"]["relation"] == [{"id": "d" * 32}, {"id": MEETING}]
