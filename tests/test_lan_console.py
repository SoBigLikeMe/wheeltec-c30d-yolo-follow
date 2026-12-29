"""Exercise the LAN UI with a stand-in HTTPS access policy and simulated car."""
import asyncio
import json
from types import SimpleNamespace

from tornado.httpclient import AsyncHTTPClient
from tornado.httpserver import HTTPServer
from tornado.testing import bind_unused_port
from tornado.web import Application, HTTPError, RequestHandler

from lan_console import install_routes, lan_links
from runtime_paths import TEMPLATES_DIR


def test_mobile_links_avoid_a_phone_loopback_and_duplicate_direct_tabs():
    lab = b'<a class="row reconstruction" href="http://127.0.0.1:8772/"><svg></svg></a><a href="/room">Room</a>'
    assert b'127.0.0.1' not in lan_links('/lab', lab)
    assert b'href="/room"' in lan_links('/lab', lab)
    paper = lan_links('/paper/', b'<a class="link" href="/lab">Lab</a>')
    assert lan_links('/paper/', paper).count(b'href="/direct"') == 1


def test_lan_console_keeps_access_checks_and_shares_direct_controls():
    calls = []
    paused = False

    class Robot(RequestHandler):
        def get(self):
            if self.request.path == '/api/camera.jpg':
                self.set_header('Content-Type', 'image/jpeg')
                self.finish(b'frame')
            elif self.request.path == '/api/state':
                self.finish({'state': 'idle'})
            elif paused:
                raise HTTPError(404)
            else:
                assert self.request.headers.get('X-Wheeltec-Direct') == '1'
                self.finish('<a href="/direct">Drive</a><a href="http://127.0.0.1:8770/">Paper</a>')

        def post(self):
            calls.append((self.request.path, json.loads(self.request.body)))
            self.finish({'ok': True, 'motion': {'mode': 'armed', 'backend': 'direct', 'lease_held': True}})

    class AccessPolicy(RequestHandler):
        def prepare(self):
            if not self.request.headers.get('X-Test-Session'):
                raise HTTPError(401)
            paths = lan.GETS if self.request.method == 'GET' else lan.POSTS
            if self.request.path not in paths:
                raise HTTPError(404)

        async def get(self):
            self.finish('original handler')

        async def post(self):
            await self.get()

    def serve(handler):
        sock, port = bind_unused_port()
        server = HTTPServer(Application([(r'/.*', handler)]))
        server.add_socket(sock)
        return server, f'http://127.0.0.1:{port}'

    def rewrite(path, html):
        return html.replace(b'http://127.0.0.1:8770/', b'/paper/')

    lan = SimpleNamespace(Console=AccessPolicy, PAGES={'/'}, GETS={'/', '/status'}, POSTS=set(), rewrite=rewrite)

    async def run():
        nonlocal paused
        robot, upstream = serve(Robot)
        install_routes(lan, TEMPLATES_DIR, upstream, upstream)
        gateway, url = serve(lan.Console)
        client = AsyncHTTPClient()

        async def fetch(path, body=None, authorized=True):
            return await client.fetch(
                url + path, method='POST' if body is not None else 'GET',
                headers={'X-Test-Session': 'ok'} if authorized else {},
                body=json.dumps(body) if body is not None else None, follow_redirects=False, raise_error=False,
            )

        try:
            assert (await fetch('/direct', authorized=False)).code == 401
            assert (await fetch('/direct/api/arm', {}, authorized=False)).code == 401
            assert (await fetch('/direct/api/unlimited', {})).code == 404
            assert (await fetch('/shutdown', {})).code == 404
            assert (await fetch('/status')).body == b'original handler'
            home = (await fetch('/')).body
            assert b'href="/direct"' in home and b'href="/paper/"' in home
            page = (await fetch('/direct')).body
            assert b'aria-keyshortcuts="Escape"' in page and b'href="/paper/"' in page
            assert json.loads((await fetch('/direct/api/state')).body)['state'] == 'idle'
            assert (await fetch('/direct/api/camera.jpg')).body == b'frame'
            assert (await fetch('/direct/api/manual', {'owner': 'wrong'})).code == 409
            assert calls == []
            owner = json.loads((await fetch('/direct/api/arm', {})).body)['owner']
            paused = True
            assert (await fetch('/')).headers['Location'] == '/direct?paused=1'
            assert (await fetch('/direct')).code == 200
            assert (await fetch('/direct/api/heartbeat', {'owner': owner})).code == 200
            assert (await fetch('/direct/api/estop', {})).code == 200
            assert (await fetch('/direct/api/heartbeat', {'owner': owner})).code == 409
            assert calls == [('/api/direct/arm', {}), ('/api/heartbeat', {}), ('/api/estop', {})]
        finally:
            for server in (gateway, robot):
                server.stop()
                await server.close_all_connections()

    asyncio.run(run())
