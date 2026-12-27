"""Compare SLAM survey decisions offline. No model, ROS, or vehicle connection."""

import argparse
import json
import math
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from lab_exploration import decode_grid, scan_overlay, survey_proposal
from multimodal import MAX_SCAN_AGE


def read_json(path):
    if str(path).replace('\\', '/').startswith('//'):
        raise ValueError('请使用本地文件')
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict):
        raise ValueError('输入必须是 JSON 对象')
    return data


def summary(plan, source):
    options = [dict(id=c['id'], xy=c['xy'], yaw=c['yaw'], distance_m=c['distance'],
                    min_gap_m=c['min_gap_m'], visible=c['visible']) for c in plan['candidates']]
    return dict(source=source, pose=plan['pose'], window=plan['window'], review=plan['review'],
                groups=plan['groups'], reachable_groups=plan['reachable_groups'],
                start_gap_m=plan['start_gap_m'], candidates=options, reason=plan['reason'])


def replay(snapshot, *, pose=None, scan=None, after=None, preview=None):
    if (pose is None) == (scan is None):
        raise ValueError('请选择一份配对雷达记录或显式假设起点')
    if not isinstance(snapshot.get('revision'), str) or not snapshot['revision']:
        raise ValueError('缺少地图版本')
    grid = decode_grid(snapshot)
    if after is not None:
        if any(snapshot.get(key) != after.get(key)
               for key in ('revision', 'origin', 'resolution', 'width', 'height')):
            raise ValueError('更新地图与原始地图版本、坐标或边界不一致')
        updated = decode_grid(after)
    result = dict(offline_only=True, revision=snapshot['revision'], resolution_m=grid.res)
    if scan is not None:
        age = scan.get('scan_age')
        if (type(age) not in (float, int) or not 0 <= age <= MAX_SCAN_AGE
                or type(scan.get('stamp')) is not int or scan['stamp'] <= 0):
            raise ValueError('采集时补图扫描已过期')
        if scan.get('revision', snapshot['revision']) != snapshot['revision']:
            raise ValueError('雷达和地图版本不一致')
        pose, hits, gap = scan_overlay(grid, scan)
        result['scan'] = dict(stamp=scan['stamp'], age_s=age, hit_cells=int(hits.sum()), median_map_gap_m=gap)
    else:
        hits = np.zeros_like(grid.cells, dtype=bool)
    first = survey_proposal(grid, pose, hits)
    result['first'] = summary(first, 'recorded_scan' if scan is not None else 'assumed_pose_no_scan')
    if preview is not None:
        # This file contains the room map. Never overwrite the input snapshot.
        with preview.open('x', encoding='utf-8') as stream:
            json.dump(dict(first, preview_only=True, snapshot=snapshot, source=result['first']['source'],
                           scan_points=np.argwhere(hits)[:, ::-1].tolist()),
                      stream, ensure_ascii=False, allow_nan=False)
    if after is None:
        return result
    if not first['candidates']:
        result.update(estimate=None, next=None)
        return result

    # Assume the top-ranked viewpoint was reached. A second snapshot alone
    # cannot prove motion or a causal link between this view and the map delta.
    from lab_mission import observation_result

    goal = first['candidates'][0]
    change = observation_result(goal, first['review'], updated)
    result['estimate'] = dict(change, assumed_goal=goal['id'])
    seen = {grid.cell(point) for point in goal['targets']}
    for key, inspected in [('visited_only', []), ('next', goal['targets'])]:
        next_plan = survey_proposal(updated, [*goal['xy'], goal['yaw']],
                                    np.zeros_like(updated.cells, dtype=bool),
                                    visited=[goal['xy']], inspected=inspected)
        result[key] = summary(next_plan, 'assumed_arrival_no_scan')
        for item, option in zip(result[key]['candidates'], next_plan['candidates']):
            targets = {updated.cell(point) for point in option['targets']}
            item.update(repeated=len(targets & seen), novel=len(targets - seen))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path, help='本地 SLAM 地图 JSON')
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--scan', type=Path, help='与地图配对的雷达 JSON')
    source.add_argument('--pose', nargs=3, type=float, metavar=('X', 'Y', 'YAW'),
                        help='假设起点（米、米、弧度），无雷达约束')
    parser.add_argument('--after', type=Path, help='同版本更新地图，离线估算到达第一候选后的变化')
    parser.add_argument('--preview', type=Path, help='写入供 MuJoCo 回放的第一轮路线和房间地图，需使用新文件名')
    args = parser.parse_args(argv)
    try:
        if args.pose and not all(map(math.isfinite, args.pose)):
            raise ValueError('假设起点必须是有限数值')
        result = replay(read_json(args.snapshot), pose=args.pose,
                        scan=read_json(args.scan) if args.scan else None,
                        after=read_json(args.after) if args.after else None, preview=args.preview)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError, IndexError, OverflowError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
