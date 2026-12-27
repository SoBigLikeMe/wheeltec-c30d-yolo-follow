"""Verify the production console in both render modes without a robot or GPU."""

from html.parser import HTMLParser
import re
import shutil
import subprocess

from jinja2 import StrictUndefined, Template
import pytest

from runtime_paths import TEMPLATES_DIR


class Console(HTMLParser):
    def __init__(self, edge):
        super().__init__()
        self.ids = {}
        self.references = []
        template = Template((TEMPLATES_DIR / 'follow.html').read_text(encoding='utf-8'), undefined=StrictUndefined)
        self.html = template.render(edge=edge, max_speed=.25, follow_distance=.30, trial_speed=.04, trial_seconds=10)
        self.feed(self.html)

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if 'id' in fields:
            assert fields['id'] not in self.ids
            self.ids[fields['id']] = fields
        for key in ('for', 'aria-controls', 'aria-labelledby'):
            self.references.extend(fields.get(key, '').split())
        href = fields.get('href', '')
        if href.startswith('#'):
            self.references.append(href[1:])


@pytest.mark.parametrize('edge', [True, False])
def test_console_modes_keep_stop_reachable_and_launches_locked_until_status(edge):
    view = Console(edge)
    assert not set(view.references) - set(view.ids)
    assert view.ids['stop']['aria-keyshortcuts'] == 'Escape'
    assert not {'hidden', 'disabled'} & view.ids['stop'].keys()
    assert 'disabled' in view.ids['start']
    assert 'disabled' in view.ids['detection-toggle']
    assert {'focus', 'guides', 'theme', 'camera-message', 'action-error', 'follow-status'} <= view.ids.keys()
    if edge:
        for name in ('start-unlocked', 'passage-drive', 'passage-watch', 'search-start',
                     'search-patrol', 'remember', 'model-pause', 'model-resume'):
            assert 'disabled' in view.ids[name]
        for name in ('passage-drive', 'search-patrol', 'model-panel'):
            assert 'hidden' in view.ids[name]
        assert view.ids['video']['data-snapshots'] == '1'
        assert all('sector-' + side in view.ids for side in ('front', 'left', 'right', 'rear'))
    else:
        assert not {'start-unlocked', 'mode-search', 'passage-drive', 'model-panel'} & view.ids.keys()
        assert view.ids['video']['src'] == '/video'


@pytest.mark.skipif(not shutil.which('node'), reason='Node.js required to check browser scripts')
@pytest.mark.parametrize('edge', [True, False])
def test_console_scripts_parse_after_rendering(edge):
    view = Console(edge)
    scripts = re.findall(r'<script>(.*?)</script>', view.html, re.DOTALL)
    assert scripts
    subprocess.run(['node', '--check'], input='\n'.join(scripts), encoding='utf-8', check=True)
