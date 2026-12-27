import importlib.util
import math
from pathlib import Path
import sys
import threading
from types import SimpleNamespace as Obj

import numpy as np
import pytest

from follow_control import Sensors
from room_grid import RoomGrid
import semantic_memory
from semantic_memory import RoomMemory, recall


STAMP = 1_790_001_123_987_654_321
GRID = RoomGrid(np.zeros((100, 100), dtype=np.int8), 0.1, [-5, -5, 0])


def sight(memory, stamp=STAMP, **changes):
    data = dict(stamp=str(stamp), label='蓝色椅子', offset=[1, .2], source='depth')
    data.update(changes)
    return memory.remember(data, GRID, STAMP + 10, STAMP - 5_000_000_000, lambda t: (2, 1, math.pi / 2))


def test_recall_bearings_wrap_at_pi_and_require_localization():
    items = [dict(xy=[-1, 0]), dict(xy=[0, -1]), dict(xy=[0, .1])]
    assert recall(items, None, GRID) == recall(items, [1, 1, math.nan], GRID) == items
    assert recall(items, [-6, 0, 0], GRID) == items
    snapshot = recall(items, [0, 0, math.radians(-170)], GRID)
    assert [v['bearing_deg'] for v in snapshot] == [-10, 80, None]
    assert [v['range_m'] for v in snapshot] == [1, 1, .1]
    assert all('range_m' not in v for v in items)


@pytest.mark.parametrize('block', [100, -1])
def test_history_warns_about_unknown_or_blocked_view_but_excludes_object_surface(block):
    grid = RoomGrid(GRID.cells.copy(), GRID.res, GRID.origin)
    items = [dict(xy=[1, 0])]
    grid.cells[50, 60] = 100
    assert not recall(items, [0, 0, 0], grid)[0]['possible_occlusion']
    grid.cells[50, 55] = block
    assert recall(items, [0, 0, 0], grid)[0]['possible_occlusion']


def test_restart_repeated_frame_nearby_far_duplicate_names_and_map_switch(tmp_path):
    first = sight(RoomMemory(tmp_path))
    assert first['xy'] == pytest.approx([1.8, 2])
    assert first['observer'] == [2, 1, math.pi / 2]
    memory = RoomMemory(tmp_path)
    assert memory.read() == [first]
    assert sight(memory) == first
    with pytest.raises(ValueError, match='照片'):
        sight(memory, label='纸箱')
    newer = sight(memory, STAMP + 1, offset=[1.09, .2])
    assert newer['count'] == 2 and newer['id'] != first['id']
    with pytest.raises(ValueError, match='更新'):
        sight(memory)
    with pytest.raises(ValueError, match='更新'):
        memory.forget(first['id'])
    other = sight(memory, STAMP + 2, offset=[2, .2])
    box = sight(memory, STAMP + 3, label='纸箱')
    assert memory.forget(other['id']) == [box, newer]
    assert RoomMemory(tmp_path).read() == [box, newer]
    assert not RoomMemory(tmp_path / 'different').read()
    assert not any(word in memory.path.read_text(encoding='utf-8') for word in ('jpeg', 'session_id', 'boxes'))


@pytest.mark.parametrize('observer', [(-5.1, 0, 0), (0, 0, math.nan), (0, math.inf, 0)])
def test_observer_must_be_in_same_map_even_if_projected_target_is_inside(tmp_path, observer):
    memory = RoomMemory(tmp_path)
    with pytest.raises(ValueError):
        memory.remember(dict(stamp=str(STAMP), offset=[1, 0], label='椅子', source='lidar'),
                        GRID, STAMP, STAMP - 1, lambda t: observer)
    assert not memory.path.exists()


@pytest.mark.parametrize('bad', [
    dict(stamp='missing'), dict(stamp=STAMP + 11), dict(stamp=STAMP - 3_000_000_001),
    dict(source=None), dict(label=' '), dict(offset=[1, math.nan]), dict(offset=[12, 0]),
])
def test_invalid_sightings_do_not_write(tmp_path, bad):
    memory = RoomMemory(tmp_path)
    with pytest.raises(ValueError):
        sight(memory, **bad)
    assert not memory.path.exists()


def test_preserve_existing_file_on_failure_or_capacity_limit(tmp_path, monkeypatch):
    memory = RoomMemory(tmp_path)
    sight(memory)
    monkeypatch.setattr(semantic_memory, 'MAX_SIGHTINGS', 1)
    with pytest.raises(ValueError, match='已满'):
        sight(memory, STAMP + 1, label='纸团')
    monkeypatch.setattr(semantic_memory.os, 'replace', lambda *args: pytest.fail('unexpected write'))
    memory.path.write_text('broken', encoding='utf-8')
    with pytest.raises(ValueError, match='损坏'):
        sight(memory, STAMP + 1)
    assert memory.path.read_text(encoding='utf-8') == 'broken'


def test_interrupted_replace_keeps_last_record_and_cleans_temp_file(tmp_path, monkeypatch):
    memory = RoomMemory(tmp_path)
    first = sight(memory)

    def fail(*args):
        raise OSError('disk full')

    monkeypatch.setattr(semantic_memory.os, 'replace', fail)
    with pytest.raises(OSError):
        sight(memory, STAMP + 1)
    assert list(tmp_path.iterdir()) == [memory.path]
    assert memory.read() == [first]


def load(name):
    path = Path(__file__).resolve().parents[1] / 'src' / (name + '.py')
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def node(monkeypatch, tmp_path):
    # Import the real room HTTP dispatch and pose lookup without a ROS installation.
    for name, imports in {
        'yaml': '', 'rclpy': '', 'rclpy.action': 'ActionClient', 'rclpy.node': 'Node',
        'rclpy.qos': 'DurabilityPolicy QoSProfile ReliabilityPolicy', 'rclpy.time': 'Time',
        'geometry_msgs.msg': 'PoseStamped PoseWithCovarianceStamped', 'nav_msgs.msg': 'OccupancyGrid',
        'nav2_msgs.action': 'ComputePathToPose', 'tf2_ros': 'Buffer TransformListener TransformException',
    }.items():
        monkeypatch.setitem(sys.modules, name, Obj(**{key: object for key in imports.split()}))
    nav = load('room_navigation')
    nav.Time, nav.TransformException = Obj, LookupError
    room = nav.RoomNode.__new__(nav.RoomNode)
    room.lock, room.mode, room.grid = threading.RLock(), 'localize', GRID
    room.memory, room.revision = RoomMemory(tmp_path), 'current'
    room.initialized, room.initialized_ns, room.covariance = True, STAMP - 1, .02
    room.pose = lambda: [4, 4, 0]  # Latest pose must never be used for projection.
    room.get_clock = lambda: Obj(clock_type=1, now=lambda: Obj(nanoseconds=STAMP + 10))

    def lookup(parent, child, when):
        assert (parent, child, when.nanoseconds) == ('map', 'base_footprint', STAMP)
        return Obj(transform=Obj(translation=Obj(x=1, y=-1), rotation=Obj(w=1, x=0, y=0, z=0)))

    room.buffer = Obj(lookup_transform=lookup)
    return room


def test_missing_tf_bad_localization_and_frame_before_reset_fail_closed(node):
    data = dict(stamp=str(STAMP), offset=[1, 0], label='纸团', source='depth')
    node.initialized_ns = STAMP + 1
    with pytest.raises(ValueError, match='拍摄'):
        node.dispatch('/remember', data)
    node.initialized_ns = STAMP - 1
    for node.covariance in (None, math.nan, .2):
        with pytest.raises(ValueError, match='AMCL'):
            node.dispatch('/remember', data)
    node.covariance = .02

    def missing(*args):
        raise LookupError

    node.buffer.lookup_transform = missing
    with pytest.raises(ValueError, match='拍摄时刻'):
        node.dispatch('/remember', data)
    assert node.memory.read() == []


def test_static_search_to_saved_map_uses_photo_intrinsics_never_commands_motion(node, monkeypatch):
    monkeypatch.setenv('WHEELTEC_EDGE_MODEL', 'offline')
    monkeypatch.delenv('WHEELTEC_VIEW_ONLY', raising=False)
    viewer = load('camera_viewer')
    viewer.actuator_request = lambda *a, **kw: pytest.fail('must not issue commands')
    client = viewer.app.test_client()

    def bridge(op, data=None):
        assert not viewer.lock.locked()
        return node.dispatch('/' + op, data)

    viewer.room_bridge = bridge
    now = viewer.time.monotonic()
    viewer.passage.beat('local', now)
    viewer.passage.start('蓝色椅子', False, now)
    sid = viewer.passage.id
    viewer.search.begin(sid, '蓝色椅子')
    depth = np.full((120, 160), 2000, dtype=np.uint16)
    depth[30:90, 20:100] = 1000
    sensors = Sensors(depth, 1., .5, 10., None)
    viewer.latest_search_sensors = Sensors(depth, 2., .75, 10., None)
    for i in (-1, 0):
        key = str(STAMP + i)
        post = dict(session_id=sid, observation_id=key, label='伪造', offset=[5, 5])
        viewer.search.issue(dict(captured_at=now + i, observation_id=key, jpeg='private'), sensors)
        viewer.search.apply(key, [[125, 250, 625, 750]], now, True)
        if i == -1:
            assert client.post('/search/remember', json=post).status_code == 409
    for changes in (dict(session_id='old'), dict(observation_id='old')):
        assert client.post('/search/remember', json={**post, **changes}).status_code == 409
    assert node.memory.read() == []
    result = client.post('/search/remember', json=post)
    assert result.status_code == 200, result.json
    item = result.json['sighting']
    assert item['label'] == '蓝色椅子' and item['source'] == 'depth'
    assert item['observer'] == [1, -1, 0]
    assert item['xy'] == pytest.approx([2.10749, -.87495])
    assert client.get('/room/sightings').json == dict(revision='current', sightings=recall([item], node.pose(), GRID))
    node.covariance = None
    assert client.get('/room/sightings').json == dict(revision='current', sightings=[item])
    viewer.passage.execute = True
    assert client.post('/search/remember', json=post).status_code == 409
    viewer.passage.stop(now, '人工停止')
    assert client.post('/search/remember', json=post).status_code == 409
    delete = dict(revision='old', id=item['id'])
    assert client.post('/room/forget', json=delete).status_code == 409
    assert client.post('/room/forget', json=dict(delete, revision='current')).json['sightings'] == []
