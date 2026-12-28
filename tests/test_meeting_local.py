"""Laptop recorder recovery. No microphone, speech model or server."""
import json
import sys
import threading
import time
from urllib.request import Request, urlopen

import pytest

from test_meeting import local

SPEECH = [{'start': 0, 'end': 1, 'text': '안녕하세요'}]


def wait_until(check):
    deadline = time.monotonic() + 10
    while not check() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert check()


@pytest.fixture
def page_server(tmp_path):
    sent = []
    recorder = local.Recorder(tmp_path, 'x', recognize=lambda _: SPEECH, deliver=lambda t: sent.append(t) or '# 회의록')
    server = local.ThreadingHTTPServer(('127.0.0.1', 0), local.handler(recorder, 'secret', lambda: server.server_port))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f'http://127.0.0.1:{server.server_port}/', recorder, sent
    server.shutdown(); server.server_close()


@pytest.fixture
def chrome():
    api = pytest.importorskip('playwright.sync_api')
    with api.sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel='chrome', args=['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream'])
        except api.Error:
            pytest.skip('Chrome is not installed')
        yield browser
        browser.close()


def begin(page, url):
    page.goto(url + '#secret')
    page.check('#ok'); page.fill('#title', '기관 미팅'); page.click('#start')
    page.wait_for_function("document.getElementById('state').textContent.startsWith('기록 중')")


def test_lost_microphone_is_shown_and_can_still_be_stopped(chrome, page_server):
    url, _, sent = page_server
    page = chrome.new_page()
    begin(page, url)
    page.wait_for_timeout(500)
    # Unplugging ends the track and fires 'ended'; a script's stop() alone does not fire it.
    page.evaluate("()=>{const t=stream.getTracks()[0];t.stop();t.dispatchEvent(new Event('ended'))}")
    page.wait_for_function("rec.state==='inactive'")
    page.wait_for_timeout(700)  # Longer than the timer that used to restore '기록 중'.
    assert '마이크 연결이 끊겨' in page.inner_text('#state')
    page.click('#stop')
    page.wait_for_function("document.getElementById('out').textContent==='# 회의록'", timeout=10000)
    assert sent[0]['title'] == '기관 미팅'


def test_reloaded_page_can_finish_the_recording(chrome, page_server):
    url, recorder, sent = page_server
    page = chrome.new_page()
    begin(page, url)
    wait_until(lambda: recorder.current['size'])
    page.close()
    page = chrome.new_page()
    page.goto(url + '#secret')
    page.wait_for_function("!document.getElementById('stop').disabled")
    page.check('#ok')
    assert '진행 중인 기록' in page.inner_text('#state') and page.is_disabled('#start')
    page.click('#stop')
    page.wait_for_function("document.getElementById('out').textContent==='# 회의록'", timeout=10000)
    assert sent[0]['title'] == '기관 미팅' and page.is_enabled('#start')


def test_status_reports_an_unfinished_recording(page_server):
    url, recorder, sent = page_server
    def post(path, body=b''):
        return json.load(urlopen(Request(url + path, data=body, headers={'X-Token': 'secret'})))
    assert not post('status').get('recording')
    post('start', b'{}'); post('chunk', b'audio')
    assert post('status')['recording']
    assert not post('stop').get('recording')
    wait_until(lambda: recorder.state['minutes'])
    assert len(sent) == 1


@pytest.mark.parametrize('meta', [True, False])
def test_send_retries_leftover_audio_with_its_title_and_time(tmp_path, monkeypatch, capsys, meta):
    def fail(_):
        raise RuntimeError
    recorder = local.Recorder(tmp_path, 'x', recognize=fail)
    recorder.start('기관 미팅'); recorder.chunk(b'audio')
    meeting, recorder.current = recorder.current, None
    recorder.process(meeting)
    audio = tmp_path / (meeting['id'] + '.audio')
    assert f'--send "{audio}"' in recorder.state['message']
    if not meta:  # Left behind by a version that did not save it.
        audio.with_suffix('.meta').unlink()
    sent = []
    monkeypatch.setattr(local, 'ssh_command', lambda _: [])
    monkeypatch.setattr(local.Recorder, 'transcribe', lambda *_: SPEECH)
    monkeypatch.setattr(local.Recorder.__init__, '__kwdefaults__',
                        {'deliver': lambda t: sent.append(t) or '# 회의록', 'recognize': None})
    monkeypatch.setattr(sys, 'argv', ['meeting_local.py', '--send', str(audio)])
    with pytest.raises(SystemExit) as done:
        local.main()
    assert done.value.code == 0 and '# 회의록' in capsys.readouterr().out
    assert set(sent[0]) == {'id', 'title', 'started', 'segments'} and sent[0]['id'] == meeting['id']
    assert sent[0]['title'] == ('기관 미팅' if meta else '') and abs(sent[0]['started'] - meeting['started']) < 5
    assert {p.suffix for p in tmp_path.iterdir()} == {'.json', '.md'}
