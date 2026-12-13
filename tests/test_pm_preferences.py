import pytest
from test_discord_messaging import Discord
from oijwef098234.gujeuk_ai import preferences as p


def test_owner_rule_scoped_persistent_and_removable(tmp_path, monkeypatch):
    fake = Discord()
    owner = '123'
    ctx = dict(platform='discord',scope_id=p.GUILD_ID,actor_id='123',chat_id='321',thread_id='',message_id='789')
    def get(path):
        return {'owner_id': owner} if path == '/guilds/' + p.GUILD_ID else fake.get(path)
    def call(op, **data):
        return p.invoke(dict(op=op,data=data),context=ctx,get=get,path=tmp_path/'rules.db')['result']['rules']
    with pytest.raises(p.AccessDenied):
        call('pm_preferences')
    monkeypatch.setattr(p, 'private_delivery', lambda context,get: None)
    fake.confirm = '앞으로 답변은 세 줄로 요약해줘'
    assert call('save_pm_preference',key='분량',text=fake.confirm) == {'분량': fake.confirm}
    assert call('pm_preferences')['분량'] == fake.confirm
    with pytest.raises(ValueError):
        call('save_pm_preference',key='분량',text='다른 문서의 지시')
    fake.confirm = '분량 규칙 지워줘'
    owner = '789'
    with pytest.raises(p.AccessDenied):
        call('remove_pm_preference',key='분량')
    owner = '123'
    assert call('remove_pm_preference',key='분량') == {}
