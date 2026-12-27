"""Operator-confirmed object sightings, scoped to one saved room. No navigation inputs."""

import json
import math
import os
from pathlib import Path
import tempfile
import uuid


MAX_SIGHTINGS = 128
MERGE_RADIUS_M = 0.20
SOURCES = ('lidar_depth', 'depth', 'lidar')


def _label(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 300:
        raise ValueError('物体名称无效')
    return value.strip()


def _pair(value):
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or not all(type(x) in (int, float) and -1e6 < x < 1e6 for x in value)):
        raise ValueError('物体坐标无效')
    return value


def _stamp(value):
    # Keep ROS nanoseconds as a string across JSON/JavaScript boundaries.
    if not isinstance(value, str) or not (value.isascii() and value.isdigit() and 1 <= len(value) <= 19):
        raise ValueError('缺少有效的图像时间戳')
    return int(value)


def _observer(value):
    if (not isinstance(value, (list, tuple)) or len(value) != 3
            or type(value[2]) not in (float, int) or not -math.pi <= value[2] <= math.pi):
        raise ValueError('拍摄位姿无效')
    _pair(value[:2])
    return list(value)


def _inside(grid, xy):
    col, row = grid.cell(xy)
    height, width = grid.cells.shape
    return 0 <= col < width and 0 <= row < height


def recall(items, pose, grid):
    """Snapshot bearings are display-only. Never serialize them into the map."""
    if (not pose or len(pose) != 3 or not all(math.isfinite(v) for v in pose)
            or not _inside(grid, pose[:2])):
        return items
    x, y, yaw = pose
    results = []
    for item in items:
        if not _inside(grid, item['xy']):
            results.append(item)
            continue
        dx, dy = item['xy'][0] - x, item['xy'][1] - y
        radius = math.hypot(dx, dy)
        angle = math.atan2(dy, dx) - yaw
        bearing = math.degrees(math.atan2(math.sin(angle), math.cos(angle)))
        result = dict(item, range_m=round(radius, 2), bearing_deg=None)
        if radius >= MERGE_RADIUS_M:
            result['bearing_deg'] = round(bearing)
            # The surface of a chair or box may itself be occupied on the saved grid.
            fraction = 1 - MERGE_RADIUS_M / radius
            end = grid.cell((x + dx * fraction, y + dy * fraction))
            result['possible_occlusion'] = not grid.sees(grid.cell((x, y)), end)
        results.append(result)
    return results


class RoomMemory:
    """The caller serializes edits under RoomNode.lock. One atomic file per saved map."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.path = self.folder / 'sightings.json'

    def read(self):
        try:
            raw = self.path.read_text(encoding='utf-8')
        except FileNotFoundError:
            return []
        try:
            data = json.loads(raw)
            items = data['items']
            if (data['version'] != 1 or data['map_id'] != self.folder.name
                    or not isinstance(items, list) or len(items) > MAX_SIGHTINGS):
                raise ValueError
            for item in items:
                _label(item['label'])
                _pair(item['xy'])
                _observer(item['observer'])
                if (item['source'] not in SOURCES or _stamp(item['stamp']) <= 0
                        or type(item['count']) is not int or item['count'] < 1
                        or uuid.UUID(hex=item['id']).hex != item['id']):
                    raise ValueError
            return items
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise ValueError('物体记录损坏或与地图不符，已保留原文件') from exc

    def _save(self, items):
        data = dict(version=1, map_id=self.folder.name, items=items)
        tmp = tempfile.NamedTemporaryFile(dir=self.folder, mode='w', encoding='utf-8', delete=False)
        try:
            with tmp:
                json.dump(data, tmp, ensure_ascii=False, allow_nan=False)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp.name, self.path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    def remember(self, data, grid, now_ns, initialized_ns, pose_at):
        stamp = _stamp(data.get('stamp'))
        if stamp <= initialized_ns or not 0 <= now_ns - stamp <= 3_000_000_000:
            raise ValueError('图像已过期或拍摄时尚未定位，请等待新画面')
        label = _label(data.get('label'))
        source = data.get('source')
        forward, left = _pair(data.get('offset'))
        if source not in SOURCES or forward <= 0:
            raise ValueError('缺少可信测距')
        observer = _observer(pose_at(stamp))
        x, y, angle = observer
        cs, sn = math.cos(angle), math.sin(angle)
        xy = [x + forward * cs - left * sn, y + forward * sn + left * cs]
        if not _inside(grid, observer[:2]) or not _inside(grid, _pair(xy)):
            raise ValueError('观察点或目标在地图之外，请复核定位')
        items = self.read()
        for item in items:
            if _stamp(item['stamp']) == stamp:
                if item['label'] == label:
                    return item
                raise ValueError('这张照片已有其他记录，请等待新画面')
        matches = [i for i in items if i['label'] == label and math.dist(i['xy'], xy) <= MERGE_RADIUS_M]
        previous = min(matches, key=lambda i: math.dist(i['xy'], xy), default=None)
        if previous and stamp < _stamp(previous['stamp']):
            raise ValueError('该位置已有更新的记录')
        if previous:
            items.remove(previous)
        elif len(items) >= MAX_SIGHTINGS:
            raise ValueError('本地图物体记录已满，请先移除旧记录')
        # Rotate the id so that an old tab cannot delete a newer sighting.
        item = dict(id=uuid.uuid4().hex, label=label, xy=xy, observer=observer, source=source,
                    stamp=str(stamp), count=previous['count'] + 1 if previous else 1)
        self._save([item, *items])
        return item

    def forget(self, identifier):
        items = self.read()
        remaining = [i for i in items if i['id'] != identifier]
        if len(remaining) == len(items):
            raise ValueError('记录已更新或移除，请重新读取地图')
        self._save(remaining)
        return remaining
