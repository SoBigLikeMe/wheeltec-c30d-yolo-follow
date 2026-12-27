import base64
from io import BytesIO
import json
import math
import shutil
import subprocess

import numpy as np
from PIL import Image
import pytest

import exploration_service as service
from lab_exploration import (_routes, _visible, clearance_field, decode_grid, plan, propose,
                             scan_overlay, survey_proposal)
from room_grid import RoomGrid, required_spacing, route_gap
from runtime_paths import TEMPLATES_DIR


@pytest.fixture(autouse=True)
def pause_file(monkeypatch, tmp_path):
    path = tmp_path / 'vlm.paused'
    monkeypatch.setattr(service.model_power, 'PAUSED', path)
    return path


def lab():
    cells = np.zeros((54, 68), np.int8)
    cells[[0, -1], :] = 100
    cells[:, [0, -1]] = 100
    cells[12:42, 56:64] = -1
    return RoomGrid(cells, .05, [-1., -1., 0.])


def snapshot(g):
    data = BytesIO()
    Image.fromarray(np.where(g.cells < 0, 205, np.where(g.cells == 0, 254, 0))[::-1].astype('uint8')).save(
        data, 'PNG')
    return dict(image=base64.b64encode(data.getvalue()).decode(), width=g.cells.shape[1],
                height=g.cells.shape[0], origin=g.origin, resolution=g.res, mode='mapping', revision='lab')


def test_windowed_survey_restores_global_cells_and_keeps_live_hits_and_zones():
    cells = np.full((825, 830), 100, np.int8)
    cells[480:534, 480:548] = lab().cells
    full = RoomGrid(cells, .05, [-25., -25., 0.])
    grid = decode_grid(snapshot(full))
    pose = [*grid.world((500, 500)), 0.]
    hits = np.zeros_like(cells, bool)
    result = survey_proposal(grid, pose, hits)
    x, y, w, h = result['window']
    assert x > 0 and y > 0 and w * h <= 400_000
    assert result['candidates'] and result['edges']
    for option in result['candidates']:
        assert option['path'][0] == [500, 500] and option['path'][-1] == option['cell']
        assert option['xy'] == pytest.approx(grid.world(option['cell']))
        assert option['aim'] in result['edges']
        assert all(cells[j, i] == 0 for i, j in option['path'])
        assert all(cells[grid.cell(point)[::-1]] == -1 for point in option['targets'])
    assert not survey_proposal(grid, pose, hits, blocked=[[-.1, -.1, .1, .1]])['candidates']
    hits[500, 500] = True
    assert not survey_proposal(grid, pose, hits)['candidates']
    with pytest.raises(ValueError):
        survey_proposal(grid, pose, hits[:30])
    with pytest.raises(ValueError):
        decode_grid(dict(snapshot(full), width=2500, height=2500))


def test_expanded_map_without_walls_cannot_validate_scan():
    grid = RoomGrid(np.zeros((825, 830), np.int8), .05, [-25., -25., 0.])
    scan = dict(scan_age=.02, ranges=[1.] * 180, angle_increment=math.tau / 180, angle_min=0.,
                range_min=.1, range_max=6., mapping=dict(pose=[0., 0., 0.], laser_xy=[0., 0.],
                                                        axes=[[1., 0.], [0., 1.]]))
    with pytest.raises(ValueError, match='定位'):
        scan_overlay(grid, scan)


def test_candidates_stay_in_known_space_and_avoid_blocked_rectangles():
    grid = lab()
    blocked = [[.4, -.4, .7, .4]]
    result = plan(grid, [0., 0., 0.], blocked=blocked)
    assert 1 <= len(result['candidates']) <= 3 and result['reachable_groups'] == 1
    assert not result['candidates'][0]['tight']  # Prefer the open route.
    for c in result['candidates']:
        assert c['min_gap_m'] >= .05 and c['distance'] > 0
        assert bool(c['tight']) == (c['min_clearance'] < .35)
        assert c['path'][0] == list(grid.cell([0, 0])) and c['cell'] == c['path'][-1]
        assert grid.cells[tuple(c['aim'][::-1])] == -1
        for x, y in c['path']:
            wx, wy = grid.world([x, y])
            assert grid.safe((x, y))
            assert not (.4 <= wx <= .7 and -.4 <= wy <= .4)
    assert not plan(grid, [0, 0, 0], bounds=[-1, -1, 0, 0])['candidates']
    assert not plan(grid, [0, 0, 0], blocked=[[-1, -1, .1, .1]])['candidates']
    with pytest.raises(ValueError):
        plan(grid, [0, 0, 0], bounds=[0, 0, 1, math.nan])
    with pytest.raises(ValueError):
        plan(grid, [50, 0, 0])


def test_no_corner_cutting_unknown_shortcut_or_wall_visibility():
    grid = lab()
    grid.cells[:, 36] = 100
    assert not plan(grid, [0, 0, 0])['candidates']
    assert not propose(grid, [0, 0, 0])['candidates']
    cells = np.eye(2, dtype=bool)
    _, costs, _ = _routes(cells, np.ones((2, 2)), .05, (0, 0))
    assert np.isinf(costs[1])
    assert not _visible(cells, np.array([[0, 0]]), np.array([[1, 1]])).any()


def test_visible_obstruction_is_not_counted_as_explored_space():
    grid = lab()
    grid.cells[:, 50] = 100
    result = propose(grid, [0, 0, 0])
    assert result['review'] and not result['simulation']
    assert result['candidates'] and result['reachable_groups'] == 0
    for c in result['candidates']:
        assert grid.cells[tuple(c['aim'][::-1])] == 100


@pytest.mark.parametrize('review', [False, True])
def test_prior_stops_do_not_hide_alternate_views_or_block_the_start(review):
    grid = lab()
    if review:
        grid.cells[:, 50] = 100
    pose = [*grid.world((20, 20)), 0.]
    bounds = [1.8, -.35, 1.85, 1.05]
    first = propose(grid, pose, bounds=bounds, survey=True)
    visited = [pose[:2], *[c['xy'] for c in first['candidates']]]
    again = propose(grid, pose, bounds=bounds, survey=True, visited=visited)
    assert first['candidates'] and again['candidates']
    assert first['review'] == again['review'] == review
    for item in again['candidates']:
        assert item['path'][0] == [20, 20]
        assert all(math.dist(item['xy'], old) >= .45 for old in visited)
        assert item['visible'] == len(item['targets']) > 0
        assert all(grid.cells[grid.cell(point)[::-1]] == (100 if review else -1)
                   for point in item['targets'])
    assert not propose(grid, pose, bounds=bounds, survey=True, visited=visited,
                       max_route_m=.2)['candidates']


def test_remembered_frontier_uses_world_coordinates_and_preserves_last_cell():
    grid = lab()
    pose = [*grid.world((20, 20)), 0.]
    bounds = [1.8, -.35, 1.85, 1.05]
    first = propose(grid, pose, bounds=bounds)
    targets = json.loads(json.dumps(first['candidates'][0]['targets'], allow_nan=False))
    assert len(targets) == len(first['edges']) > 5
    shifted = RoomGrid(grid.cells[2:, 3:], grid.res,
                       [grid.origin[0] + 3 * grid.res, grid.origin[1] + 2 * grid.res, 0.])
    pending = propose(shifted, pose, bounds=bounds, inspected=targets[:-1])
    assert pending['groups'] == len(pending['edges']) == 1
    last = pending['candidates'][0]
    assert last['visible'] == 1 and last['targets'][0] == pytest.approx(targets[-1])
    # A wall would be eligible for review if an uninspected frontier were still present.
    shifted.cells[:, 47] = 100
    assert propose(shifted, pose, bounds=bounds)['review']
    complete = propose(shifted, pose, bounds=bounds, inspected=targets)
    assert complete['groups'] == 0 and not complete['candidates'] and not complete['review']
    assert '均已检查' in complete['reason']


def test_review_ignores_inspected_surface_and_honors_remaining_distance():
    grid = lab()
    grid.cells[:, 50] = 100
    pose = [*grid.world((20, 20)), 0.]
    first = propose(grid, pose)['candidates'][0]
    checked = {tuple(xy) for xy in first['targets']}
    again = propose(grid, pose, inspected=checked)
    assert again['review'] and again['candidates']
    assert all(checked.isdisjoint(map(tuple, c['targets'])) for c in again['candidates'])
    nearby = propose(grid, pose, max_route_m=.01)
    assert nearby['review'] and nearby['candidates'][0]['cell'] == [20, 20]


def test_route_budget_uses_actual_path_and_includes_offset_to_start_cell():
    grid = lab()
    grid.cells[:32, 34] = 100
    pose = [*grid.world((20, 20)), 0.]
    bounds = [1.8, -.35, 1.85, 1.05]
    unconstrained = plan(grid, pose, bounds=bounds, survey=True)
    # This wall requires a detour. Straight-line filtering would keep the second view.
    assert any(math.dist(pose[:2], c['xy']) < 1.4 < c['distance'] for c in unconstrained['candidates'])
    limited = plan(grid, pose, bounds=bounds, survey=True, max_route_m=1.4)
    assert limited['candidates'] and all(c['distance'] <= 1.4 for c in limited['candidates'])
    # A shorter, lower-scoring path must not be swallowed by an over-budget winner.
    short = plan(grid, pose, bounds=bounds, survey=True, max_route_m=.6)
    assert .6 < unconstrained['candidates'][0]['distance']
    assert short['candidates'] and all(c['distance'] <= .6 for c in short['candidates'])
    grid = lab()
    pose[0] += .02
    assert plan(grid, pose, max_route_m=.021)['candidates']
    assert not plan(grid, pose, max_route_m=.019)['candidates']


def test_live_hits_block_path_and_conservative_margin_is_preserved():
    grid = lab()
    hits = np.zeros_like(grid.cells, bool)
    hits[:, 36] = True
    assert not plan(grid, [0, 0, 0], hits)['candidates']
    hits[:] = False
    hits[20, 14] = True
    assert not plan(grid, [0, 0, 0], hits)['candidates']
    # The unsnapped start is closer to this return. No fallback below 5 cm.
    assert not propose(grid, [0, 0, 0], hits)['candidates']
    centered = [*grid.world((20, 20)), 0.]
    alt = propose(grid, centered, hits)
    assert alt['simulation'] and alt['candidates'][0]['tight']
    assert .05 < alt['start_gap_m'] < .10 and alt['auto_clearance_m'] == .05
    hits[20, 20] = True
    assert not propose(grid, [0, 0, 0], hits)['candidates']


def test_first_segment_measures_the_actual_approach_to_each_blocked_cell():
    grid = lab()
    x, y = grid.world((20, 20))
    free = np.ones_like(grid.cells, bool)
    free[26, 18] = False
    # The vehicle is off-centre, away from the closest obstacle.
    pose = [x + .020, y - .024, 0.]
    distance = clearance_field(grid, free, pose)[20, 20]
    assert distance == pytest.approx(math.hypot(.10, .30))
    assert distance > required_spacing(grid.res)
    # A second, equally close wall on the other side now vetoes the start.
    free[14, 22] = False
    assert clearance_field(grid, free, pose)[20, 20] <= required_spacing(grid.res)
    # The perpendicular foot is inside this segment, not at either endpoint.
    free[:] = True
    free[22, 22] = False
    pose = [x + .024, y - .020, 0.]
    assert clearance_field(grid, free, pose)[20, 20] == pytest.approx(.0044 / math.hypot(.024, .020))


def test_first_segment_keeps_map_edges_and_forbidden_start_blocked():
    grid = lab()
    x, y = grid.world((5, 10))
    free = np.ones_like(grid.cells, bool)
    pose = [x - .021, y, 0.]
    assert clearance_field(grid, free, pose)[10, 5] == pytest.approx(.279)
    free[10, 5] = False
    assert clearance_field(grid, free, pose)[10, 5] == 0.


@pytest.mark.parametrize('res', [.01, .025, .05, .10])
def test_route_bound_covers_obstacle_corner_and_half_diagonal_between_samples(res):
    spacing = required_spacing(res)
    assert spacing > .25 + res / math.sqrt(2)
    assert route_gap(spacing, res) == pytest.approx(.05)
    assert route_gap(spacing - .001, res) < .05


def test_narrow_lane_keeps_five_cm_even_in_fallback_previews():
    cells = np.zeros((13, 120), np.int8)
    cells[[0, -1], :] = 100
    cells[1:-1, 110:] = -1
    grid = RoomGrid(cells, .05, [0., 0., 0.])
    pose = [*grid.world((10, 6)), 0.]
    result = propose(grid, pose)
    assert result['candidates'] and result['padding_m'] < .30
    # These centre cells are excluded by Nav2 after accounting for wall thickness.
    survey = propose(grid, pose, survey=True)
    assert not survey['candidates'] and survey['padding_m'] > .30
    for c in result['candidates']:
        assert c['tight'] and c['distance'] > 2
        assert .05 <= c['min_gap_m'] <= .075 and c['min_clearance'] < .35
    # One side protrudes by a cell, leaving only 50 cm between the walls.
    hits = np.zeros_like(cells, bool)
    hits[1, 30:35] = True
    assert not propose(grid, pose, hits)['candidates']


def test_patrol_sweep_checks_between_poses_unknowns_and_map_edges():
    cells = np.zeros((42, 60), np.int8)
    cells[20, 30] = -1
    grid = RoomGrid(cells, .05, [0., 0., 0.])
    start, end = grid.world((18, 25)), grid.world((42, 25))
    assert grid.safe_segment(start, start) and grid.safe_segment(end, end)
    assert not grid.safe_segment(start, end)
    assert grid.safe_segment(grid.world((18, 26)), grid.world((42, 26)))
    assert not grid.safe_segment((.24, .8), (.5, .8))


def test_decode_scan_rejects_stale_missing_tf_and_inconsistent_grid():
    grid = lab()
    data = snapshot(grid)
    assert np.array_equal(grid.cells, decode_grid(data).cells)
    with pytest.raises(ValueError):
        decode_grid(dict(data, height=60))
    ranges = np.ones(180)
    grid.cells[0:41, 0:41] = 100
    scan = dict(stamp=1, scan_age=.02, ranges=ranges, angle_increment=math.tau / 180, angle_min=0.,
                range_min=.1, range_max=6., mapping=dict(pose=[0., 0., 0.], laser_xy=[0., 0.],
                                                        axes=[[1., 0.], [0., -1.]]))
    pose, hits, gap = scan_overlay(grid, scan)
    assert gap == 0 and hits.sum() > 70
    for change in [dict(scan_age=.6), dict(mapping=None), dict(ranges=[None] * 60)]:
        with pytest.raises(ValueError):
            scan_overlay(grid, {**scan, **change})
    grid.cells.fill(0)
    with pytest.raises(ValueError):
        scan_overlay(grid, scan)


def test_model_cannot_introduce_commands_and_visual_class_is_advisory():
    verdict = dict(choice='A', scene='柜子', risk='blocked', reason='边界')
    with pytest.raises(ValueError):
        service.validate_verdict(dict(verdict, choice='forward'), ['hold', 'A'])
    with pytest.raises(ValueError):
        service.validate_verdict(dict(verdict, velocity=.5), ['hold', 'A'])
    service.validate_verdict(verdict, ['hold', 'A'])
    assert verdict['choice'] == 'A'
    with pytest.raises(ValueError):
        service.read_robot('/teleop/start')


@pytest.mark.parametrize('risk', ['person', 'blocked', 'uncertain', 'none'])
def test_review_separates_image_from_map_ranking_and_robot_clearance(monkeypatch, risk):
    grid = lab()
    result = propose(grid, [0., 0., 0.], np.zeros_like(grid.cells, bool), None, [])
    result.update(virtual=False, lidar_reason='')
    monkeypatch.setattr(service.http, 'open', lambda *a, **kw: BytesIO(
        ('{"data":[{"id":"' + service.ENGINES[0][1] + '"}]}').encode()))
    calls = []
    def query(url, model, prompt, context, mime, picture, properties):
        calls.append(mime)
        if mime == 'jpeg':
            return dict(scene='人和办公椅', risk=risk)
        assert '人和办公椅' not in str(context) and 'risk' not in context
        return dict(choice='A', reason='路线较短')
    monkeypatch.setattr(service, 'query_model', query)
    verdict = service.review(result, grid, 'image', {})
    assert verdict['risk'] == risk and verdict['choice'] == 'A'
    assert calls == ['jpeg', 'png']
    result['lidar_reason'] = '车身附近有障碍：front'
    assert service.review(result, grid, 'image', {})['choice'] == 'hold'
    assert calls[-1] == 'jpeg'
    result['virtual'] = True
    assert service.review(result, grid, 'image', {})['choice'] == 'A'


@pytest.mark.parametrize('change', [dict(scan_age_s=.251), dict(obstacle_source=None),
                                    dict(lidar_reason='雷达覆盖不足：rear'), dict(lidar_reason=None)])
def test_lidar_degradation_during_model_inference_revokes_live_choice(monkeypatch, change):
    grid = lab()
    clear = dict(scan_age_s=.08, obstacle_source='lidar', lidar_reason='', sectors={})
    states = iter([clear, {**clear, **change}])
    monkeypatch.setattr(service, 'stationary', lambda: dict(passage=next(states)))
    monkeypatch.setattr(service, 'read_robot', lambda key: snapshot(grid) if key == '/room/map' else ('jpg', '1'))
    stamps = iter([10, 20])
    monkeypatch.setattr(service, 'read_scan', lambda _: (
        {'stamp': next(stamps)}, [0, 0, 0], np.zeros_like(grid.cells, bool), .05))
    monkeypatch.setattr(service, 'review', lambda *args: {'choice': 'A'})
    result = service.analyze(dict(vision=True))
    assert result['preview_only'] and result['verdict']['choice'] == 'hold'
    assert result['verdict']['reason'] == result['lidar_reason'] != ''


def test_stale_results_detect_changed_pixels_even_when_dimensions_are_unchanged():
    s = snapshot(lab())
    pose = [0, 0, math.pi]
    service.unchanged(s, s, pose, [0, 0, -math.pi])
    for fresh, other in [(dict(s, image='changed'), pose), (dict(s, revision='new'), pose),
                         (s, [0, .2, math.pi]), (s, [0, 0, 0])]:
        with pytest.raises(ValueError):
            service.unchanged(s, fresh, pose, other)


def test_endpoint_has_local_origin_and_no_drive_operation(monkeypatch):
    with service.app.test_client() as client:
        url = 'http://127.0.0.1:8771/plan'
        headers = {'Origin': service.VIEWER}
        assert client.post(url, json={}).status_code == 403
        assert client.post(url, json={}, headers={'Origin': 'http://example.org'}).status_code == 403
        assert client.post('/plan', json={}, headers=headers).status_code == 403
        assert client.post(url, json={'execute': True}, headers=headers).status_code == 409
        assert client.post(url + '/drive', json={}, headers=headers).status_code == 404
        assert client.options(url, headers=headers).headers['Access-Control-Allow-Origin'] == service.VIEWER
        monkeypatch.setattr(service, 'analyze', lambda body: dict(preview_only=True))
        assert client.post(url, json={}, headers=headers).get_json()['preview_only']


def test_paused_preview_uses_only_geometry(monkeypatch, pause_file):
    pause_file.touch()
    grid = lab()
    monkeypatch.setattr(service, 'stationary', lambda: {'passage': {'sectors': {}}})

    def map_only(key):
        assert key == '/room/map'
        return snapshot(grid)

    monkeypatch.setattr(service, 'read_robot', map_only)
    stamps = iter([1, 2])
    monkeypatch.setattr(service, 'read_scan', lambda _: (
        {'stamp': next(stamps)}, [0, 0, 0], np.zeros_like(grid.cells, bool), .05))
    monkeypatch.setattr(service, 'review', lambda *args: pytest.fail('model woke up'))
    result = service.analyze(dict(vision=True))
    assert result['preview_only'] and result['camera'] is None and result['verdict'] is None
    assert '已暂停' in result['warning']


def test_change_during_inference_revokes_old_vote(monkeypatch):
    grid = lab()
    monkeypatch.setattr(service, 'stationary', lambda: {'passage': {'sectors': {}}})
    monkeypatch.setattr(service, 'read_robot', lambda key: snapshot(grid) if key == '/room/map' else ('jpg', '1'))
    blank = np.zeros_like(grid.cells, bool)
    start = grid.cell([0, 0])
    occupied = blank.copy()
    occupied[start[::-1]] = True
    scans = iter([({'stamp': i}, [0, 0, 0], h, .05) for i, h in enumerate([blank, occupied])])
    monkeypatch.setattr(service, 'read_scan', lambda _: next(scans))
    monkeypatch.setattr(service, 'review', lambda *args: {'choice': 'A'})
    result = service.analyze(dict(vision=True))
    assert result['preview_only'] and result['verdict'] is None and not result['candidates']
    assert '撤销' in result['warning']


def test_busy_or_moving_vehicle_blocks_analysis(monkeypatch):
    motor = dict(sent={'forward_mps': 0., 'turn_rad_s': 0.},
                 odometry={'forward_mps': .1, 'turn_rad_s': 0., 'age_s': .05})
    monkeypatch.setattr(service, 'read_robot', lambda key: dict(idle=True, control_age_s=.01, actuator=motor))
    with pytest.raises(ValueError, match='停稳'):
        service.analyze({})


@pytest.mark.skipif(not shutil.which('node'), reason='Node.js is needed to exercise the page script')
def test_review_display_separates_wall_checks_and_unresolved_cells():
    page = (TEMPLATES_DIR / 'expedition.html').read_text(encoding='utf-8')
    method = page[page.index('function reviewText('):page.index('function showVisits(')]
    subprocess.run(['node', '-e', method + """
const assert = require('node:assert/strict');
const observation = {attempted:9,new_free:4,new_occupied:3,unresolved:2};
assert.match(reviewText(observation), /目标 9 格.*空地 4 格.*占用 3 格.*仍未知 2 格/);
assert.match(reviewText({...observation,review:true}), /轮廓 9 格，不计新增/);
"""], check=True, timeout=10)


@pytest.mark.skipif(not shutil.which('node'), reason='Node.js is needed to exercise the page script')
def test_heading_check_unwraps_angles_and_resets_after_motion_and_missing_samples():
    page = (TEMPLATES_DIR / 'expedition.html').read_text(encoding='utf-8')
    method = page[page.index('function compareYaw('):page.index('async function checkHeading()')]
    subprocess.run(['node', '-e', method + """
const assert = require('node:assert/strict');
const samples = [];
function sample(ms, yaw, x=0) {
  return compareYaw(samples, {at:ms, odom:[x,0,0], yaw});
}
sample(0,Math.PI-.001);
assert.ok(sample(2000,-Math.PI+.001).change < .2);
for(let i=2; i<=10; i++) sample(2000*i,-Math.PI+.004*i);
assert.ok(sample(22000,-Math.PI+.044).change > 1.5);
assert.equal(sample(24000,1,.05).duration,0);
assert.equal(sample(30000,1,.05).duration,0);
"""], check=True, timeout=10)
