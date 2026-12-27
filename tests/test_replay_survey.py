"""Local map replay has no vehicle, ROS, model or MuJoCo dependencies."""

import base64
from io import BytesIO
import json
import math
from pathlib import Path
import sys

import numpy as np
from PIL import Image
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ops'))
import replay_survey as replay


def snapshot(region=205):
    pixels = np.full((80, 80), 254, np.uint8)
    pixels[[0, -1], :] = pixels[:, [0, -1]] = 0
    pixels[20:60, 64:72] = region
    png = BytesIO()
    Image.fromarray(pixels[::-1]).save(png, 'PNG')
    return dict(revision='lab', mode='mapping', width=80, height=80, origin=[-2., -2., 0.],
                resolution=.05, image=base64.b64encode(png.getvalue()).decode())


def scan():
    # Walls of the square room, omitting the unknown sector on the right.
    angles = np.arange(180) * math.tau / 180
    distances = 1.975 / np.maximum(abs(np.cos(angles)), abs(np.sin(angles)))
    distances[np.cos(angles) > .7] = 0.
    return dict(stamp=123, scan_age=.05, ranges=distances.tolist(), angle_min=0.,
                angle_increment=math.tau / 180, range_min=.1, range_max=6.,
                mapping=dict(pose=[0., 0., 0.], laser_xy=[0., 0.], axes=[[1., 0.], [0., 1.]]))


def test_offline_cli_is_deterministic_and_labels_assumed_pose(tmp_path, capsys):
    path = tmp_path / 'map.json'
    path.write_text(json.dumps(snapshot()), encoding='utf-8')
    args = [str(path), '--pose', '0', '0', '0']
    replay.main(args)
    text = capsys.readouterr().out
    replay.main(args)
    assert capsys.readouterr().out == text
    data = json.loads(text)
    assert data['offline_only'] and 'scan' not in data and 'estimate' not in data
    assert data['first']['source'] == 'assumed_pose_no_scan'
    assert data['first']['window'] == [0, 0, 80, 80] and data['first']['candidates']
    with pytest.raises(SystemExit):
        replay.main([*args, '--scan', str(path)])


@pytest.mark.parametrize('region,field', [(205, 'unresolved'), (254, 'new_free'), (0, 'new_occupied')])
def test_recheck_uses_goal_memory_and_discards_previous_scan(region, field, monkeypatch):
    calls = []
    proposal = replay.survey_proposal

    def capture(grid, pose, hits, **memory):
        result = proposal(grid, pose, hits, **memory)
        calls.append((hits.any(), memory, result))
        return result

    monkeypatch.setattr(replay, 'survey_proposal', capture)
    data = replay.replay(snapshot(), scan=scan(), after=snapshot(region))
    assert data['scan']['hit_cells'] >= 30 and data['first']['source'] == 'recorded_scan'
    assert len(calls) == 3 and calls[0][0] and not calls[1][0] and not calls[2][0]
    goal = calls[0][2]['candidates'][0]
    assert calls[1][1] == dict(visited=[goal['xy']], inspected=[])
    assert calls[2][1] == dict(visited=[goal['xy']], inspected=goal['targets'])
    assert all(option['repeated'] == 0 for option in data['next']['candidates'])
    if region == 205:
        assert any(option['repeated'] > 0 for option in data['visited_only']['candidates'])
    assert data['next']['pose'] == [*goal['xy'], goal['yaw']]
    assert data['next']['source'] == 'assumed_arrival_no_scan'
    assert data['estimate'][field] == data['estimate']['attempted'] == len(goal['targets']) > 0
    assert all(math.dist(goal['xy'], option['xy']) >= .45 for option in data['next']['candidates'])


def test_export_is_an_offline_simulation_input_and_cannot_overwrite(tmp_path):
    target = tmp_path / 'preview.json'
    original = snapshot()
    replay.replay(original, scan=scan(), preview=target)
    exported = json.loads(target.read_text(encoding='utf-8'))
    assert exported['snapshot'] == original and exported['preview_only']
    assert exported['candidates'][0]['path'] and exported['scan_points']
    with pytest.raises(FileExistsError):
        replay.replay(original, pose=[0., 0., 0.], preview=target)


def test_incompatible_snapshots_and_stale_scan_fail_closed():
    original = snapshot()
    for change in (dict(origin=[-1., -2., 0.]), dict(resolution=.06), dict(revision='other'),
                   dict(width=81), dict(height=79)):
        with pytest.raises(ValueError, match='地图'):
            replay.replay(original, pose=[0., 0., 0.], after=dict(original, **change))
    for change in (dict(scan_age=.251), dict(stamp=0), dict(mapping=None), dict(revision='other')):
        with pytest.raises(ValueError):
            replay.replay(original, scan=dict(scan(), **change))
    no_frontier = replay.replay(snapshot(254), pose=[0., 0., 0.], after=original)
    assert not no_frontier['first']['candidates']
    assert no_frontier['estimate'] is no_frontier['next'] is None
