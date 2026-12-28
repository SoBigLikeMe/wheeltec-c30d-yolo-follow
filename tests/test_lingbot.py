"""Read-only mapping and local job lifecycle, without CUDA, ROS or a network."""
import base64
from io import BytesIO
import json
import math
from types import SimpleNamespace

import numpy as np
from PIL import Image
import pytest

import lingbot_mapping as mapping
import lingbot_viewer as viewer


ORIGIN = 'http://127.0.0.1:8772'
CLIP = 'wheeltec-20260101-000000-abcdef123456.mp4'


def test_projection_and_binary_snapshot(tmp_path):
    rgb = np.full((4, 4, 3), (1, 2, 255), np.uint8)
    depth = np.full((4, 4), 2.)
    depth[0, 0], depth[0, 3] = np.nan, -1
    confidence = np.full_like(depth, 2.)
    confidence[3, 0] = .1
    pose = np.column_stack((np.eye(3), [1, 2, 3]))
    xyz, colors = mapping.project(depth, confidence, rgb, pose, np.diag([3, 3, 1]))
    np.testing.assert_allclose(xyz, [[5, -3, -4]])
    file = tmp_path / 'live.ply'
    mapping.save_cloud(file, xyz, colors, {'frames': 1, 'label': '椅子'})
    header, payload = file.read_bytes().split(b'end_header\n', 1)
    assert b'element vertex 1' in header and len(payload) == 15
    assert json.loads(header.splitlines()[2].split(b' ', 2)[2])['label'] == '椅子'
    np.testing.assert_array_equal(np.frombuffer(payload, mapping.VERTEX)['rgb'], colors)
    with pytest.raises(ValueError):
        mapping.save_cloud(file, xyz, colors, {'frames': math.nan})
    assert list(tmp_path.iterdir()) == [file]


def test_similarity_requires_translation_low_error_and_matching_yaw():
    samples = [[i, 0, 0, 1, 2 + .2 * i, math.pi / 2] for i in range(9)]
    fit = mapping.align_xy(samples)
    assert fit['rotation_scale'] == pytest.approx([0, .2])
    assert fit['offset'] == pytest.approx([1, 2])
    assert fit['rmse_m'] < 1e-6
    assert mapping.align_xy(samples[:7]) is None
    assert mapping.align_xy([samples[0]] * 10) is None
    samples[-1][-1] = 0
    assert mapping.align_xy(samples) is None
    samples[-1][-1] = math.pi / 2
    samples[-1][3] += 1
    assert mapping.align_xy(samples) is None


def test_camera_offset_and_stamp_guards():
    stamp = 1_500_000_000
    scan = dict(mapping=dict(pose=[1, 2, math.pi / 2]), scan_age=.2, stamp=stamp)
    assert mapping.scan_sample(scan, stamp, [0, 0, 0], 0., .107)[3:5] == pytest.approx([1, 2.107])
    assert mapping.scan_sample(scan, stamp - 121_000_000, [0, 0], 0., 0.) is None
    assert mapping.scan_sample(dict(scan, scan_age=.26), stamp, [0, 0], 0., 0.) is None
    assert mapping.scan_sample(dict(scan, mapping=None), stamp, [0, 0], 0., 0.) is None


def test_overlay_requires_consistent_map_and_handles_missing_layers(monkeypatch):
    # A circular wall at one metre from the last pose, right-handed map axes.
    y, x = np.mgrid[:80, :80]
    cells = np.where(abs(np.hypot(x - 40, y - 40) - 20) < 2, 0, 254).astype('uint8')
    stream = BytesIO()
    Image.fromarray(cells[::-1]).save(stream, 'PNG')
    state = dict(mode='localize', revision='room')
    stamp = 9_000_000_000
    replies = {
        '/room/state': state,
        '/lab/map': dict(state, width=80, height=80, resolution=.05, origin=[-2, -2, 0],
                         image=base64.b64encode(stream.getvalue()).decode()),
        '/room/sightings': dict(revision='room', sightings=[dict(label='门', xy=[0, 1])]),
        '/lab/cloud': dict(frame_id='map', stamp=stamp, age=.1, points=[[1, .2, .3, 255, 0, 0]]),
    }

    def get(path):
        if path not in replies:
            raise OSError('missing optional sensor')
        return replies[path]

    monkeypatch.setattr(mapping, 'robot_json', get)
    overlay = mapping.Overlay(.1)
    for i in range(8):
        t, position = stamp - (7 - i) * 10**9, (i - 7) * .1
        scan = dict(scan_age=.1, stamp=t, angle_min=0., angle_increment=math.pi / 180,
                    ranges=[1.] * 360, range_min=.1, range_max=10.,
                    mapping=dict(pose=[position, 0, 0], laser_xy=[position, 0], axes=[[1, 0], [0, 1]]))
        overlay.scans.append(('room', scan))
        overlay.observe(t, [i, 0, 0], 0)
    layers = overlay.layers
    assert layers['fit']['pairs'] == 8 and len(layers['hits']) > 30
    assert layers['objects'][0]['label'] == '门' and layers['depth'] == [[1, .2]]
    assert layers['lidar'][-1] == [.1, 0]
    json.dumps(layers, allow_nan=False)
    args = layers['fit'], overlay.samples, scan, state, stamp
    replies['/room/sightings']['revision'] = 'other'
    replies['/lab/cloud']['stamp'] -= 900_000_000
    partial = mapping.map_layers(*args)
    assert 'objects' not in partial and 'depth' not in partial and partial['hits']
    del replies['/room/sightings']
    replies['/lab/cloud']['stamp'] = stamp
    assert mapping.map_layers(*args)['depth']
    replies['/room/state'] = dict(state, revision='other')
    assert mapping.map_layers(*args) == {}
    overlay.observe(stamp + 500_000_000, [8, 0, 0], 0)
    assert not overlay.layers
    overlay.scans.append(('other', dict(scan, stamp=stamp + 10**9)))
    overlay.observe(stamp + 10**9, [9, 0, 0], 0)
    assert len(overlay.samples) == 1 and not overlay.layers


def test_read_only_paths_and_mjpeg():
    for path in ['/follow', '/lab/start', '/teleop/recordings/../control', '/teleop/recordings/' + CLIP + '?x']:
        with pytest.raises(ValueError):
            mapping.robot_get(path)
    frame = b'--color\r\nX-Stamp-Ns: 123\r\nContent-Length: 3\r\n\r\njpg\r\n'
    assert mapping.read_jpeg(BytesIO(frame)) == (123, b'jpg')
    for bad in (frame[:-3], frame.replace(b'123', b'0'), frame.replace(b': 3', b': 3000000')):
        with pytest.raises(ValueError):
            mapping.read_jpeg(BytesIO(bad))


def test_truncated_clip_is_never_processed(monkeypatch):
    class Response(BytesIO):
        def getheader(self, key, default):
            return '4'

    monkeypatch.setattr(viewer, 'robot_get', lambda path: Response(b'123'))
    with pytest.raises(OSError):
        viewer.download_clip(CLIP, BytesIO())


def test_loopback_origin_inputs_and_result_routes(tmp_path, monkeypatch):
    client = viewer.create_app(tmp_path).test_client()
    assert client.get('/').status_code == 403
    html = client.get('/', base_url=ORIGIN).get_data(as_text=True)
    assert 'http://127.0.0.1:8769/lab' in html and '雷达对照' in html
    assert client.get('/cloud/live.ply', base_url=ORIGIN).status_code == 404
    (tmp_path / 'results/live.ply').write_bytes(b'snapshot')
    assert client.get('/cloud/live.ply', base_url=ORIGIN).data == b'snapshot'
    assert client.get('/cloud/current.ply', base_url=ORIGIN).status_code == 404
    assert client.post('/stop', base_url=ORIGIN, json={}).status_code == 403
    assert client.post('/start', base_url=ORIGIN, json={}, headers={'Origin': 'http://evil.invalid'}).status_code == 403

    def start(**params):
        return client.post('/start', base_url=ORIGIN, json=params, headers={'Origin': ORIGIN})

    for source, start_at, seconds in [('live', 1, 20), ('live', 0, True), ('live', 0, 101),
                                      ('../' + CLIP, 0, 10), (CLIP, -5, 80), (CLIP, 0, 9)]:
        assert start(source=source, start=start_at, seconds=seconds).status_code == 400
    monkeypatch.setattr(viewer.Jobs, 'run', lambda self, data: False)
    assert start(source='live', seconds=10).status_code == 409


def test_cancel_preserves_last_good_snapshot_and_removes_preview(tmp_path):
    jobs = viewer.Jobs(tmp_path)
    jobs.kind = 'live'
    final = jobs.folder / 'live.ply'
    final.write_bytes(b'previous')
    jobs.current.write_bytes(b'preview')
    jobs.current.with_suffix('.ply.tmp').write_bytes(b'incomplete')
    stopped = []
    jobs.process = SimpleNamespace(terminate=lambda: stopped.append(True), stdout=[], wait=lambda: 0)
    assert jobs.result('live') == jobs.current
    assert not jobs.run({'source': CLIP, 'start': 5, 'seconds': 30})
    jobs.stop()
    jobs.watch()
    assert stopped and not jobs.process
    assert list(jobs.folder.iterdir()) == [final] and final.read_bytes() == b'previous'
