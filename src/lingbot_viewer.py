"""Loopback-only 3D viewer. Each bounded reconstruction owns its CUDA process."""
from contextlib import ExitStack
from http.client import HTTPException
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from flask import Flask, abort, render_template, request, send_file

from lingbot_mapping import reconstruct, robot_get, robot_json
from runtime_paths import TEMPLATES_DIR
from teleop_recording import CLIP, MAX_BYTES, MAX_SECONDS

HOME = Path.home() / '.local/share/wheeltec-lingbot'
PORT = 8772
HOSTS = {f'127.0.0.1:{PORT}', f'localhost:{PORT}'}


def validate(data):
    if not isinstance(data, dict):
        raise ValueError('请指定采集来源')
    source, seconds, start = data.get('source'), data.get('seconds'), data.get('start', 0)
    if not isinstance(source, str) or (source != 'live' and not CLIP.fullmatch(source)):
        raise ValueError('请选择车端录像或实时相机')
    if type(seconds) is not int or not 10 <= seconds <= 100:
        raise ValueError('时长应为 10 至 100 秒')
    if type(start) is not int or not 0 <= start < MAX_SECONDS or (source == 'live' and start):
        raise ValueError('录像起点无效')
    return source, start, seconds


def download_clip(name, out):
    with robot_get('/teleop/recordings/' + name) as response:
        size = int(response.getheader('Content-Length', 0))
        if not 0 < size <= MAX_BYTES:
            raise ValueError('车端录像大小无效')
        while chunk := response.read(256 * 1024):
            if out.tell() + len(chunk) > size:
                raise ValueError('录像长度异常')
            out.write(chunk)
        if out.tell() != size:
            raise OSError('录像下载中断')
        out.seek(0)


def worker():
    source, start, seconds = validate(json.loads(sys.argv[2]))
    video = None
    try:
        with ExitStack() as files:
            if source != 'live':
                print('进度 正在读取车端录像', flush=True)
                # Linux releases the anonymous video even on SIGTERM or worker failure.
                clip = files.enter_context(tempfile.TemporaryFile(dir=HOME / 'inputs'))
                download_clip(source, clip)
                video = f'/proc/self/fd/{clip.fileno()}'
            print('进度 正在加载 LingBot-Map，首次加载可能需要一两分钟', flush=True)
            camera_x = json.loads((HOME / 'calibration.json').read_text())['camera_link_x_m']
            reconstruct(HOME / 'models/lingbot-map.pt', HOME / 'results/current.ply',
                        video=video, clip_name=source if video else None,
                        start=start, seconds=seconds, camera_x=camera_x,
                        progress=lambda line: print('进度 ' + line, flush=True))
    except (OSError, ValueError, HTTPException, RuntimeError) as exc:
        print('错误 ' + str(exc).split('\n')[0][:170], flush=True)
        raise


class Jobs:
    def __init__(self, home):
        self.folder = home / 'results'
        self.folder.mkdir(exist_ok=True)
        self.current = self.folder / 'current.ply'
        self.process = None
        self.lock = threading.Lock()
        self.kind = None
        self.message = '待机，启动重建时才会加载模型'
        self.cancelling = False

    def run(self, params):
        source, _, _ = validate(params)
        with self.lock:
            if self.process:
                return False
            self.current.unlink(missing_ok=True)
            self.process = subprocess.Popen(
                [sys.executable, '-Bu', str(Path(__file__).resolve()), '--worker', json.dumps(params)],
                stdout=subprocess.PIPE, encoding='utf-8')
            self.kind = 'live' if source == 'live' else 'recording'
            self.message = '正在启动重建'
            self.cancelling = False
            threading.Thread(target=self.watch, daemon=True).start()
        return True

    def watch(self):
        error = ''
        for line in self.process.stdout:
            if line.startswith('进度 '):
                self.message = line[3:].strip()
            elif line.startswith('错误 '):
                error = line[3:].strip()
        code = self.process.wait()
        with self.lock:
            try:
                if self.cancelling:
                    self.message = '已停止重建，保留上次完成的结果'
                elif code or not self.current.exists():
                    self.message = error or '未完成重建，请检查模型、显存和相机连接'
                else:
                    self.current.replace(self.folder / (self.kind + '.ply'))
                    self.message = '重建完成，已释放模型显存'
                self.current.unlink(missing_ok=True)
                self.current.with_suffix('.ply.tmp').unlink(missing_ok=True)
            except OSError:
                self.message = '结果文件写入失败，请检查磁盘空间'
            finally:
                self.process = self.kind = None

    def stop(self):
        with self.lock:
            if self.process:
                self.cancelling = True
                self.message = '正在结束本机重建'
                self.process.terminate()

    def result(self, kind):
        if kind not in ('recording', 'live'):
            abort(404)
        if self.kind == kind and self.current.exists():
            return self.current
        return self.folder / (kind + '.ply')


def create_app(home=HOME):
    jobs = Jobs(home)
    app = Flask(__name__, template_folder=str(TEMPLATES_DIR))
    app.config['MAX_CONTENT_LENGTH'] = 2048

    @app.before_request
    def local_only():
        if request.host not in HOSTS:
            abort(403)
        if request.method == 'POST':
            if request.headers.get('Origin') != 'http://' + request.host or not request.is_json:
                abort(403)

    @app.after_request
    def private(response):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Cross-Origin-Resource-Policy'] = 'same-origin'
        return response

    @app.get('/')
    def page():
        return render_template('lingbot.html')

    @app.get('/clips')
    def clips():
        try:
            return robot_json('/teleop/recordings')
        except (OSError, HTTPException, ValueError):
            return {'error': '录像列表暂不可用，请检查 8769 连接'}, 503

    @app.get('/state')
    def state():
        with jobs.lock:
            versions = {}
            for kind in ('recording', 'live'):
                file = jobs.result(kind)
                if file.is_file():
                    versions[kind] = str(file.stat().st_mtime_ns)
            return dict(kind=jobs.kind, preview=bool(jobs.kind and jobs.current.is_file()),
                        message=jobs.message, versions=versions)

    @app.get('/cloud/<kind>.ply')
    def cloud(kind):
        with jobs.lock:
            file = jobs.result(kind)
            if not file.is_file():
                abort(404)
            return send_file(file.open('rb'), mimetype='application/octet-stream',
                             as_attachment=True, download_name=f'wheeltec-{kind}.ply')

    @app.post('/start')
    def start():
        try:
            if not jobs.run(request.get_json(silent=True)):
                return {'error': '已有一项重建正在进行'}, 409
        except ValueError as exc:
            return {'error': str(exc)}, 400
        return {'ok': True}, 202

    @app.post('/stop')
    def stop():
        jobs.stop()
        return {'ok': True}

    return app


if __name__ == '__main__':
    os.umask(0o077)
    if sys.argv[1:2] == ['--worker']:
        worker()
    else:
        create_app().run(host='127.0.0.1', port=PORT, threaded=True, use_reloader=False)
