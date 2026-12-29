"""Extend the installed Wheeltec HTTPS gateway without changing its network policy."""
import asyncio
import json
from pathlib import Path
import re

from jinja2 import Environment, FileSystemLoader
from tornado.httpclient import AsyncHTTPClient, HTTPClientError
from tornado.web import HTTPError

from drive_session import DRIVE_ACTIONS, DRIVE_READS, DriveSession, command_timeout


VIEWER_PAGES = {'/', '/teleop', '/room', '/lab'}
PREFIX = '/direct/api/'


def lan_links(path, html):
    """Keep mobile links on the authenticated origin, including older GPU templates."""
    if path == '/lab':
        # LingBot only has a desktop loopback listener. A phone cannot reach it at 127.0.0.1.
        html = re.sub(
            rb'<a [^>]*href="http://127\.0\.0\.1:8772/"[^>]*>.*?</a>',
            '<span class="meta">LingBot 三维重建仅限控制电脑</span>'.encode(), html, count=1, flags=re.S,
        )
    if path == '/paper/' and b'href="/direct"' not in html:
        lab = b'<a class="link" href="/lab"'
        html = html.replace(lab, '<a class="link" href="/direct">极速直驱</a>'.encode() + lab, 1)
    return html


def install_routes(lan, templates, viewer='http://127.0.0.1:18769', drive='http://127.0.0.1:12345'):
    """Register only UI routes. The original prepare(), login and stream handlers stay in charge."""
    env = Environment(loader=FileSystemLoader(templates), autoescape=True)
    direct = env.get_template('direct.html').render().encode()
    lan.PAGES.add('/direct')
    lan.GETS.add('/direct')
    lan.GETS.update(PREFIX + key for key in DRIVE_READS)
    lan.POSTS.update(PREFIX + key for key in DRIVE_ACTIONS)
    original_rewrite = lan.rewrite

    def rewrite(path, html):
        return lan_links(path, original_rewrite(path, html))

    lan.rewrite = rewrite

    async def send(action, body):
        result = await AsyncHTTPClient().fetch(
            drive + '/api/' + DRIVE_ACTIONS[action], method='POST',
            headers={'Content-Type': 'application/json'}, body=json.dumps(body),
            request_timeout=command_timeout(action), follow_redirects=False, raise_error=False,
        )
        data = json.loads(result.body)
        if not isinstance(data, dict):
            raise ValueError
        return result.code, data

    session = DriveSession(send)

    class UnifiedConsole(lan.Console):
        async def get(self):
            # The installed handler delegates approved JSON posts to get() after authentication.
            path = self.request.path
            if path == '/direct':
                self.set_header('Content-Type', 'text/html; charset=utf-8')
                self.finish(lan.rewrite(path, direct))
            elif path.startswith(PREFIX):
                try:
                    await self.drive_request(path[len(PREFIX):])
                except (OSError, HTTPClientError, asyncio.TimeoutError):
                    raise HTTPError(503)
            elif path in VIEWER_PAGES and self.request.method == 'GET':
                await self.viewer_page(path)
            else:
                await super().get()

        async def viewer_page(self, path):
            try:
                reply = await AsyncHTTPClient().fetch(
                    viewer + self.request.uri, headers={'X-Wheeltec-Direct': '1'},
                    request_timeout=5, follow_redirects=False, raise_error=False,
                )
            except (OSError, HTTPClientError, asyncio.TimeoutError):
                self.redirect('/direct?paused=1')
                return
            if reply.code in (404, 502, 503):
                # While direct control is active the viewer responds only to /healthz.
                self.redirect('/direct?paused=1')
                return
            if reply.code != 200 or not reply.headers.get('Content-Type', '').startswith('text/html'):
                raise HTTPError(502)
            self.set_header('Content-Type', 'text/html; charset=utf-8')
            self.finish(lan.rewrite(path, reply.body))

        async def drive_request(self, action):
            if self.request.method == 'POST' and action in DRIVE_ACTIONS:
                if len(self.request.body) > 1024:
                    raise HTTPError(413)
                try:
                    body = json.loads(self.request.body)
                except ValueError:
                    raise HTTPError(400)
                status, result = await session.execute(action, body)
                self.set_status(status)
                self.finish(result)
                return
            if self.request.method != 'GET' or action not in DRIVE_READS:
                raise HTTPError(404)
            reply = await AsyncHTTPClient().fetch(
                drive + '/api/' + action, request_timeout=3, follow_redirects=False, raise_error=False,
            )
            expected = 'image/jpeg' if action == 'camera.jpg' and reply.code == 200 else 'application/json'
            if reply.headers.get('Content-Type', '').split(';')[0] != expected or 300 <= reply.code < 400:
                raise HTTPError(502)
            self.set_status(reply.code)
            self.set_header('Content-Type', expected)
            self.finish(reply.body)

    lan.Console = UnifiedConsole


if __name__ == '__main__':
    # Supplied by the existing on-vehicle installation, including its private WLAN settings.
    import gateway

    install_routes(gateway, Path(__file__).resolve().parent / 'templates')
    asyncio.run(gateway.main())
