# /// script
# requires-python = ">=3.12,<3.14"
# dependencies = ["faster-whisper==1.2.1", "av>=11,<19"]
# ///
"""Record a face-to-face meeting on this laptop and turn it into minutes.

    GUJEUK_AI_SSH_TARGET=user@host uv run scripts/meeting_local.py

A private page opens in the browser. Audio never leaves this computer: it is
transcribed here and deleted. Only the text goes to your server over SSH.
"""
import argparse
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time
import webbrowser

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from oijwef098234.gujeuk_ai.agent import ssh_command  # noqa: E402

FOLDER = Path(os.environ.get('GUJEUK_AI_DATA_DIR', '~/.local/share/gujeuk-ai')).expanduser() / 'meetings'
MAX_AUDIO = 1024 ** 3
PAGE = '''<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>회의 기록</title><style>
:root{color-scheme:light dark;font:16px/1.6 system-ui}body{max-width:44rem;margin:3rem auto;padding:0 1rem}
input[type=text]{width:100%;box-sizing:border-box;font:inherit;padding:.6rem}label{display:block;margin:1rem 0}
button{font:inherit;padding:.6rem 1.2rem;margin-right:.5rem}meter{width:100%}pre{white-space:pre-wrap;border-top:1px solid #8886;padding-top:1rem}
</style><h1>회의 기록</h1><label>회의 제목<input id="title" type="text" maxlength="100"></label>
<label><input id="ok" type="checkbox"> 참석자 모두에게 녹음과 전사를 알리고 동의를 받았어요</label>
<button id="start" disabled>시작</button><button id="stop" disabled>종료하고 회의록 만들기</button>
<p id="state" role="status">동의를 확인하면 시작할 수 있어요.</p><meter id="level" max="1" aria-label="마이크 입력 크기"></meter><pre id="out"></pre>
<script>
const $=id=>document.getElementById(id),token=location.hash.slice(1);let rec,stream,lock,began,timer,stopped,queue=Promise.resolve(),failed=false,recording=false,active=false;
const post=(path,body)=>fetch(path,{method:'POST',headers:{'X-Token':token},body}).then(async r=>{const j=await r.json();if(!r.ok)throw Error(j.error);return j});
const ready=()=>$('start').disabled=!$('ok').checked||active;$('ok').onchange=ready;
$('start').onclick=async()=>{active=true;ready();$('out').textContent='';failed=false;try{
 stream=await navigator.mediaDevices.getUserMedia({audio:true});await post('/start',JSON.stringify({title:$('title').value}));
 rec=new MediaRecorder(stream,{audioBitsPerSecond:48000});stopped=new Promise(r=>rec.onstop=r);
 stream.getTracks().forEach(t=>t.onended=()=>{clearInterval(timer);$('level').value=0;$('state').textContent='마이크 연결이 끊겨 녹음이 멈췄어요. 종료를 누르면 지금까지의 기록으로 회의록을 만들어요.'});
 rec.ondataavailable=e=>{if(e.data.size)queue=queue.then(()=>post('/chunk',e.data)).catch(()=>{failed=true;$('state').textContent='일부 음성을 저장하지 못했어요. 회의를 종료해 주세요.'})};
 rec.start(3000);recording=true;began=Date.now();$('stop').disabled=false;try{lock=await navigator.wakeLock.request('screen')}catch{}
 const ctx=new AudioContext(),an=ctx.createAnalyser(),buf=new Float32Array(an.fftSize);ctx.createMediaStreamSource(stream).connect(an);
 timer=setInterval(()=>{an.getFloatTimeDomainData(buf);$('level').value=Math.min(1,Math.max(...buf.map(Math.abs))*2);if(!failed&&rec.state==='recording'){const s=(Date.now()-began)/1000|0;$('state').textContent=`기록 중 ${s/60|0}분 ${s%60}초 · 이 탭을 닫지 마세요`}},300);
}catch(e){stream?.getTracks().forEach(t=>t.stop());$('state').textContent='시작하지 못했어요. 마이크 권한을 확인해 주세요. '+e.message;active=false;ready()}};
$('stop').onclick=async()=>{$('stop').disabled=true;clearInterval(timer);
 if(recording){if(rec.state!=='inactive')rec.stop();await stopped;stream.getTracks().forEach(t=>t.stop());lock?.release();await queue;recording=false}
 try{await post('/stop','')}catch{}poll()};
async function poll(){try{const s=await post('/status','');if(recording)return;active=s.busy||s.recording;ready();$('stop').disabled=!s.recording;$('state').textContent=s.message;if(s.minutes)$('out').textContent=s.minutes;if(s.busy)setTimeout(poll,2000)}catch{$('state').textContent='기록 프로그램과 연결이 끊겼어요. 터미널을 확인해 주세요.'}}
onbeforeunload=e=>{if(recording)e.preventDefault()};poll();
</script></html>'''


def private_file(path, data, *, append=False):
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | (os.O_APPEND if append else os.O_TRUNC)
    with os.fdopen(os.open(path, flags, 0o600), 'ab' if append else 'wb') as out:
        out.write(data)


def send(transcript):
    """Fixed server command; the transcript travels only through SSH stdin."""
    command = ssh_command('exec docker exec -i --user hermes -e HOME=/opt/data -e PYTHONPATH='
        '/opt/data/workspace/gujeuk-pm/src:/opt/hermes:/opt/hermes/.venv/lib/python3.14/site-packages gujeuk-pm-hermes '
        '/opt/hermes/.venv/bin/python -B -m oijwef098234.gujeuk_ai.meeting import')
    result = subprocess.run(command, input=json.dumps(transcript).encode(), capture_output=True, timeout=1500)
    try:
        reply = json.loads(result.stdout.decode().strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError('server_unavailable') from None
    if not reply.get('ok'):
        raise RuntimeError('server_rejected')
    return reply['minutes']


class Recorder:
    def __init__(self, folder, model, *, deliver=send, recognize=None):
        self.folder, self.model, self.deliver, self.recognize = folder, model, deliver, recognize
        self.lock, self.current = threading.Lock(), None
        self.state = {'busy': False, 'message': '동의를 확인하면 시작할 수 있어요.', 'minutes': ''}

    def start(self, title):
        with self.lock:
            if self.current or self.state['busy']:
                raise ValueError('이미 기록하거나 정리하고 있어요.')
            meeting = {'id': secrets.token_hex(8), 'title': str(title)[:100], 'started': time.time()}
            # Kept beside the audio until it is transcribed, so --send can recover the title and time.
            private_file(self.folder / (meeting['id'] + '.meta'), json.dumps(meeting, ensure_ascii=False).encode())
            self.current = meeting | {'size': 0}
            self.state = {'busy': False, 'recording': True, 'minutes': '', 'message':
                '진행 중인 기록이 있어요. 다른 탭에서 녹음하고 있지 않다면 여기서 종료해 회의록을 만들 수 있어요.'}

    def chunk(self, data):
        with self.lock:
            if not self.current:
                raise ValueError('진행 중인 기록이 없어요.')
            if self.current['size'] + len(data) > MAX_AUDIO:
                raise ValueError('녹음이 최대 크기를 넘었어요.')
            private_file(self.folder / (self.current['id'] + '.audio'), data, append=True)
            self.current['size'] += len(data)

    def stop(self):
        with self.lock:
            if not self.current:
                raise ValueError('진행 중인 기록이 없어요.')
            meeting, self.current = self.current, None
            self.state = {'busy': True, 'message': '이 노트북에서 전사하고 있어요. 첫 실행은 모델을 내려받아 더 걸려요.', 'minutes': ''}
        threading.Thread(target=self.process, args=(meeting,), daemon=True).start()

    def transcribe(self, path):
        if self.recognize:
            return self.recognize(path)
        from faster_whisper import WhisperModel
        parts, _ = WhisperModel(self.model, device='cpu', compute_type='int8').transcribe(
            str(path), language='ko', vad_filter=True, condition_on_previous_text=False)
        return [{'start': round(p.start, 1), 'end': round(p.end, 1), 'text': p.text.strip()} for p in parts
                if p.text.strip() and not (p.no_speech_prob > 0.6 and p.avg_logprob < -1)]

    def process(self, meeting):
        audio, text = (self.folder / (meeting['id'] + ext) for ext in ('.audio', '.json'))
        try:
            transcript = {k: meeting[k] for k in ('id', 'title', 'started')} | {'segments': self.transcribe(audio)}
            private_file(text, json.dumps(transcript, ensure_ascii=False).encode())
            audio.unlink()
            audio.with_suffix('.meta').unlink(missing_ok=True)
        except Exception as error:
            print('전사 실패:', type(error).__name__, file=sys.stderr)
            self.state = {'busy': False, 'message': f'전사하지 못했어요. 녹음이 남아 있으니 --send "{audio}" 로 다시 시도해 주세요.', 'minutes': ''}
            return
        self.upload(text, transcript)

    def resend(self, path):
        if path.suffix != '.audio':
            return self.upload(path, json.loads(path.read_text()))
        info = path.stat()
        meeting = {'title': '', 'started': getattr(info, 'st_birthtime', info.st_mtime)}
        try:
            meeting |= json.loads(path.with_suffix('.meta').read_text())
        except (OSError, ValueError):
            print('제목과 시작 시각 기록이 없어 파일 시각을 써요.', file=sys.stderr)
        self.process(meeting | {'id': path.stem})

    def upload(self, path, transcript):
        self.state = {'busy': True, 'message': '서버에서 회의록을 만들고 있어요.', 'minutes': ''}
        try:
            minutes = self.deliver(transcript)
            private_file(path.with_suffix('.md'), minutes.encode())
            self.state = {'busy': False, 'message': f'회의록을 만들었어요. {path.with_suffix(".md")}', 'minutes': minutes}
        except Exception as error:
            print('회의록 생성 실패:', type(error).__name__, file=sys.stderr)
            self.state = {'busy': False, 'minutes': '', 'message':
                f'전사는 끝났지만 회의록을 만들지 못했어요. 서버 연결을 확인하고 --send "{path}" 로 다시 보내 주세요.'}


def handler(recorder, token, port):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, body, kind='application/json'):
            self.send_response(status)
            for key, value in {'Content-Type': kind + '; charset=utf-8', 'Content-Length': str(len(body)),
                               'Cache-Control': 'no-store', 'X-Frame-Options': 'DENY', 'Referrer-Policy': 'no-referrer'}.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def local(self):  # Blocks other sites, including DNS rebinding.
            return self.headers.get('Host') == f'127.0.0.1:{port()}'

        def do_GET(self):
            if not self.local() or self.path != '/':
                return self.reply(404, b'{}')
            self.reply(200, PAGE.encode(), 'text/html')

        def do_POST(self):
            size = self.headers.get('Content-Length', '')
            if not self.local() or not compare_digest(self.headers.get('X-Token', '').encode(), token.encode()):
                return self.reply(403, b'{"error":"forbidden"}')
            if not size.isdigit() or int(size) > 16 * 1024 * 1024:
                return self.reply(413, b'{"error":"too_large"}')
            body = self.rfile.read(int(size))
            try:
                if self.path == '/start':
                    recorder.start(json.loads(body).get('title', ''))
                elif self.path == '/chunk':
                    recorder.chunk(body)
                elif self.path == '/stop':
                    recorder.stop()
                elif self.path != '/status':
                    return self.reply(404, b'{}')
                self.reply(200, json.dumps(recorder.state, ensure_ascii=False).encode())
            except ValueError as error:
                self.reply(400, json.dumps({'error': str(error)}, ensure_ascii=False).encode())
            except OSError:
                self.reply(500, '{"error":"파일을 저장하지 못했어요."}'.encode())
    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--model', default='small', help='tiny/base/small/medium/large-v3/turbo; larger is slower and more accurate')
    parser.add_argument('--send', type=Path, help='retry a saved transcript .json or recording .audio')
    args = parser.parse_args()
    os.umask(0o077)
    try:
        ssh_command('true')  # Fail before recording, not after an hour-long meeting.
    except ValueError as error:
        raise SystemExit(str(error)) from None
    if args.send:
        recorder = Recorder(args.send.parent, args.model)
        recorder.resend(args.send)
        print(recorder.state['minutes'] or recorder.state['message'])
        raise SystemExit(0 if recorder.state['minutes'] else 1)
    FOLDER.mkdir(parents=True, exist_ok=True, mode=0o700)
    token = secrets.token_urlsafe(32)
    server = ThreadingHTTPServer(('127.0.0.1', 0), None)
    server.RequestHandlerClass = handler(Recorder(FOLDER, args.model), token, lambda: server.server_port)
    url = f'http://127.0.0.1:{server.server_port}/#{token}'
    print('회의 기록 화면:', url, '\n끝낼 때는 회의록이 나온 뒤 Ctrl+C를 누르세요.')
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\n종료했어요.')


if __name__ == '__main__':
    main()
