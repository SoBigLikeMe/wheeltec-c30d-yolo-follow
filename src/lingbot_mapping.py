"""Read-only LingBot-Map reconstruction on the GPU computer, never a motion source."""
from collections import deque
from http.client import HTTPConnection, HTTPException
import json
import math
import threading
import time

import numpy as np
from teleop_recording import CLIP

WIDTH, HEIGHT = 420, 308
PREFIX, WINDOW = 8, 24
SAMPLE_FPS = 3
MAX_FRAMES = 300
MAX_POINTS = 240_000
VERTEX = np.dtype([('xyz', '<f4', (3,)), ('rgb', 'u1', (3,))])
READS = {'/camera/color.mjpg', '/teleop/recordings', '/lab/map', '/lab/scan',
         '/lab/cloud', '/room/state', '/room/sightings'}
SENSOR_ERRORS = (OSError, HTTPException, ValueError, KeyError, TypeError, IndexError, AttributeError)


def atomic_write(path, data):
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_bytes(data)
    temp.replace(path)


def save_cloud(path, xyz, colors, metadata):
    """A single atomic snapshot keeps camera poses synchronized with the vertices."""
    info = json.dumps(metadata, allow_nan=False, separators=(',', ':'))
    header = ('ply\nformat binary_little_endian 1.0\ncomment wheeltec ' + info +
              f'\nelement vertex {len(xyz)}\nproperty float x\nproperty float y\n'
              'property float z\nproperty uchar red\nproperty uchar green\n'
              'property uchar blue\nend_header\n')
    vertices = np.empty(len(xyz), dtype=VERTEX)
    vertices['xyz'], vertices['rgb'] = xyz, colors
    atomic_write(path, header.encode('ascii') + vertices.tobytes())


def project(depth, confidence, rgb, pose, camera):
    """Decode OpenCV C2W, then express points as forward, left and up in visual units."""
    stride = 3
    v, u = np.mgrid[:depth.shape[0]:stride, :depth.shape[1]:stride]
    z, scores = depth[v, u], confidence[v, u]
    good = np.isfinite(z) & (z > 0) & np.isfinite(scores) & (scores >= 1.5)
    v, u, z = v[good], u[good], z[good]
    x = (u - camera[0, 2]) * z / camera[0, 0]
    y = (v - camera[1, 2]) * z / camera[1, 1]
    world = np.column_stack([x, y, z]) @ pose[:, :3].T + pose[:, 3]
    return world[:, [2, 0, 1]] * [1, -1, -1], rgb[v, u]


def align_xy(samples):
    """Planar similarity for display only. Require translation and independent heading agreement."""
    if len(samples) < 8:
        return None
    data = np.asarray(samples, dtype=float)
    if data.shape != (len(samples), 6) or not np.isfinite(data).all():
        return None
    visual = data[:, 0] + 1j * data[:, 1]
    metric = data[:, 3] + 1j * data[:, 4]
    a, b = visual - visual.mean(), metric - metric.mean()
    if np.max(np.abs(metric - metric[0])) < .6 or np.vdot(a, a).real < 1e-6:
        return None
    factor = np.vdot(a, b) / np.vdot(a, a).real
    shift = metric.mean() - factor * visual.mean()
    error = np.abs(visual * factor + shift - metric)
    yaw = np.angle(np.exp(1j * (data[:, 2] + np.angle(factor) - data[:, 5])))
    if (abs(factor) < 1e-5 or np.percentile(error, 95) > .12
            or np.percentile(np.abs(yaw), 95) > math.radians(15)):
        return None
    return dict(rotation_scale=[factor.real, factor.imag], offset=[shift.real, shift.imag],
                pairs=len(samples), rmse_m=float(np.sqrt(np.mean(error**2))))


def read_jpeg(stream):
    if stream.readline(96).strip() != b'--color':
        raise ValueError('相机流中断')
    headers = {}
    for _ in range(10):
        line = stream.readline(256)
        if line == b'\r\n':
            break
        key, _, value = line.partition(b':')
        headers[key.lower()] = value.strip()
    size = int(headers.get(b'content-length', 0))
    stamp = int(headers.get(b'x-stamp-ns', 0))
    if not 0 < size <= 2_000_000 or stamp <= 0:
        raise ValueError('相机帧头无效')
    payload = stream.read(size)
    if len(payload) != size or stream.read(2) != b'\r\n':
        raise ValueError('相机帧不完整')
    return stamp, payload


def robot_get(path):
    # Fixed-origin HTTP client. No proxy, redirects, authentication or control requests.
    if path not in READS and not (path.startswith('/teleop/recordings/')
                                  and CLIP.fullmatch(path[len('/teleop/recordings/'):])):
        raise ValueError('不支持的车端数据源')
    connection = HTTPConnection('127.0.0.1', 8769, timeout=3)
    try:
        connection.request('GET', path)
        response = connection.getresponse()
    except (OSError, HTTPException) as exc:
        connection.close()
        raise OSError('请检查本机 8769 是否已连上小车') from exc
    if response.status != 200:
        response.close()
        connection.close()
        raise OSError(f'车端数据暂不可用（HTTP {response.status}）')
    return response


def robot_json(path):
    with robot_get(path) as response:
        return json.loads(response.read(1_000_000))


def scan_sample(scan, stamp, center, yaw, camera_x):
    pose = (scan.get('mapping') or {}).get('pose')
    if (not pose or len(pose) != 3 or not np.isfinite(pose).all() or scan.get('scan_age') is None
            or not 0 <= scan['scan_age'] <= .25 or abs(scan['stamp'] - stamp) > 120_000_000):
        return None
    x, y, angle = pose
    return [center[0], center[1], yaw, x + camera_x * math.cos(angle),
            y + camera_x * math.sin(angle), angle]


def map_layers(fit, samples, scan, state, stamp):
    from lab_exploration import decode_grid, scan_overlay

    rev = state['revision']
    grid = robot_json('/lab/map')
    if grid.get('revision') != rev or grid.get('mode') != state['mode']:
        return {}
    # Reuse the lab's checks on laser geometry and agreement with the occupancy grid.
    _, hits, gap = scan_overlay(decode_grid(grid), scan)
    layers = dict(fit=fit, grid=grid, lidar=[s[3:5] for s in samples],
                  hits=np.argwhere(hits).tolist(), gap_m=gap)
    try:
        cloud = robot_json('/lab/cloud')
        if (cloud.get('frame_id') == 'map' and 0 <= cloud['age'] <= .5
                and abs(cloud['stamp'] - stamp) <= 500_000_000):
            layers['depth'] = [p[:2] for p in cloud['points'][:2000]
                               if len(p) >= 2 and np.isfinite(p[:2]).all()]
    except SENSOR_ERRORS:
        pass
    if state['mode'] == 'localize':
        try:
            memory = robot_json('/room/sightings')
            if memory.get('revision') == rev:
                layers['objects'] = [dict(label=s['label'], xy=s['xy'])
                                     for s in memory['sightings'][:50]
                                     if len(s['xy']) == 2 and np.isfinite(s['xy']).all()]
        except SENSOR_ERRORS:
            pass
    latest = robot_json('/room/state')
    if latest.get('revision') != rev or latest.get('mode') != state['mode']:
        return {}
    return layers


class Overlay:
    """Only compare the same map revision. A failed fit leaves the visual cloud unscaled."""

    def __init__(self, camera_x):
        self.camera_x = camera_x
        self.revision = None
        self.samples = []
        self.layers = {}
        self.last_stamp = 0
        self.scans = deque(maxlen=12)

    def collect(self, done):
        # Read in parallel with inference. Comparing to the newest scan *after*
        # a GPU pass would introduce the full processing latency into the fit.
        while not done.is_set():
            try:
                state = robot_json('/room/state')
                if not state.get('revision') or state.get('mode') not in ('mapping', 'localize'):
                    self.scans.clear()
                    done.wait(2.)
                    continue
                scan = robot_json('/lab/scan')
                if scan.get('mapping') and scan.get('stamp'):
                    self.scans.append((state['revision'], scan))
            except SENSOR_ERRORS:
                self.scans.clear()
            done.wait(.12)

    def observe(self, stamp, center, yaw):
        try:
            self.layers = {}
            if not self.scans:
                return
            rev, scan = min(tuple(self.scans), key=lambda item: abs(item[1]['stamp'] - stamp))
            sample = scan_sample(scan, stamp, center, yaw, self.camera_x)
            if sample is None:
                return
            state = robot_json('/room/state')
            if rev != state.get('revision') or state.get('mode') not in ('mapping', 'localize'):
                return
            if self.revision != rev:
                self.revision, self.samples, self.last_stamp = rev, [], 0
            if scan['stamp'] <= self.last_stamp:
                return
            self.last_stamp = scan['stamp']
            self.samples.append(sample)
            fit = align_xy(self.samples)
            if fit:
                self.layers = map_layers(fit, self.samples, scan, state, stamp)
        except SENSOR_ERRORS:
            # Optional map data can disappear independently of the camera.
            return


def live_frames(seconds, overlay):
    """Drain native MJPEG continuously. The GPU never works through a queue of old frames."""
    import cv2
    latest = deque(maxlen=1)
    done = threading.Event()

    def read():
        try:
            with robot_get('/camera/color.mjpg') as stream:
                while not done.is_set():
                    latest.append(read_jpeg(stream))
        except (OSError, HTTPException, ValueError):
            pass
        finally:
            done.set()

    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    threading.Thread(target=overlay.collect, args=(done,), daemon=True).start()
    deadline = time.monotonic() + seconds
    last, received = 0, time.monotonic()
    try:
        while time.monotonic() < deadline:
            if latest and not done.is_set():
                stamp, data = latest[-1]
                if stamp - last >= 1_000_000_000 // SAMPLE_FPS - 10_000_000:
                    bgr = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
                    if bgr is not None:
                        last, received = stamp, time.monotonic()
                        yield stamp, bgr
                        continue
            if done.is_set() or time.monotonic() - received > 5:
                raise OSError('没有收到新的车头画面，请检查 8769 相机连接')
            time.sleep(.006)
    finally:
        done.set()


def video_frames(path, start, seconds):
    import cv2
    cap = cv2.VideoCapture(str(path))
    try:
        fps = cap.get(cv2.CAP_PROP_FPS)
        if not cap.isOpened() or not 0 < fps < 1000:
            raise ValueError('无法读取录像')
        cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000)
        for i in range(round(seconds * fps)):
            if not cap.grab():
                break
            if i % max(1, round(fps / SAMPLE_FPS)) == 0:
                ok, frame = cap.retrieve()
                if ok:
                    yield int((start + i / fps) * 1e9), frame
    finally:
        cap.release()


def load_model(weights):
    import torch
    from lingbot_map.models.gct_stream import GCTStream

    if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
        raise RuntimeError('需要支持 BF16 的 NVIDIA GPU')
    if torch.cuda.mem_get_info()[0] < 10 * 1024**3:
        raise RuntimeError('可用显存不足 10 GiB，请在其他任务结束后重试')
    torch.cuda.set_per_process_memory_fraction(.55)
    torch.set_num_threads(2)
    # Allocate directly on the GPU, memory-map the checkpoint on the CPU.
    with torch.device('cuda'):
        model = GCTStream(img_size=518, patch_size=14, enable_3d_rope=True, use_sdpa=True,
                          kv_cache_sliding_window=WINDOW, kv_cache_scale_frames=PREFIX)
    state = torch.load(weights, map_location='cpu', weights_only=True, mmap=True)
    model.load_state_dict(state.get('model', state), strict=True)
    model.cuda().eval()
    model.aggregator.to(dtype=torch.bfloat16)
    model.clean_kv_cache()
    torch.cuda.empty_cache()
    return model


def reconstruct(weights, output, *, video=None, clip_name=None, start=0, seconds=60,
                camera_x=0., progress=print):
    import cv2
    import torch
    from lingbot_map.utils.pose_enc import pose_encoding_to_extri_intri

    model = load_model(weights)
    progress('正在接收画面')
    overlay = Overlay(camera_x)
    source = video_frames(video, start, seconds) if video else live_frames(seconds, overlay)
    path, batch = [], []
    points = np.empty((0, 3), np.float32)
    colors = np.empty((0, 3), np.uint8)
    rng = np.random.default_rng(42)
    count = skipped = 0
    priority = np.empty(0, dtype=np.float32)
    begin = last_write = time.monotonic()

    def publish():
        if not len(points):
            return
        info = dict(frames=count, rejected=skipped, source='recording' if video else 'live',
                    seconds=round(time.monotonic() - begin, 2), start=start, clip=clip_name,
                    duration=seconds,
                    gpu_gb=round(torch.cuda.max_memory_allocated() / 1e9, 2),
                    path=path, layers=overlay.layers if stamp - overlay.last_stamp <= 1_200_000_000 else {},
                    stamp_ns=str(stamp))
        save_cloud(output, points, colors, info)

    with torch.inference_mode():
        for stamp, frame in source:
            rgb = cv2.cvtColor(cv2.resize(frame, (WIDTH, HEIGHT), interpolation=cv2.INTER_CUBIC),
                                cv2.COLOR_BGR2RGB)
            batch.append(rgb)
            if not count and len(batch) < PREFIX:
                continue
            images = torch.from_numpy(np.stack(batch)).to('cuda').float().div_(255)
            images = images.permute(0, 3, 1, 2).contiguous()[None]
            with torch.autocast('cuda', dtype=torch.bfloat16):
                out = model(images, num_frame_for_scale=PREFIX, num_frame_per_block=len(batch),
                            causal_inference=True)
            poses, cameras = pose_encoding_to_extri_intri(out['pose_enc'].float(), (HEIGHT, WIDTH))
            poses, cameras = poses[0].cpu().numpy(), cameras[0].cpu().numpy()
            depth = out['depth'][0, :, :, :, 0].cpu().numpy()
            conf = out['depth_conf'][0].cpu().numpy()
            del out
            for i, image in enumerate(batch):
                count += 1
                pose, camera = poses[i], cameras[i]
                if (not np.isfinite(pose).all() or not np.isfinite(camera).all()
                        or min(camera[0, 0], camera[1, 1]) <= 0):
                    skipped += 1
                    continue
                xyz, color = project(depth[i], conf[i], image, pose, camera)
                if len(xyz) < 100:
                    skipped += 1
                    continue
                center = [float(pose[2, 3]), -float(pose[0, 3]), -float(pose[1, 3])]
                path.append(center)
                if not video and len(batch) == 1 and count % 3 == 0:
                    overlay.observe(stamp, center, math.atan2(-pose[0, 2], pose[2, 2]))
                points = np.concatenate((points, xyz.astype(np.float32)))
                colors = np.concatenate((colors, color))
                priority = np.concatenate((priority, rng.random(len(xyz), dtype=np.float32)))
                if len(points) > MAX_POINTS:
                    # Reservoir sampling: equal odds for early and late observations.
                    indices = np.argpartition(priority, MAX_POINTS)[:MAX_POINTS]
                    points, colors, priority = points[indices], colors[indices], priority[indices]
            batch.clear()
            if time.monotonic() - last_write >= 2:
                publish()
                last_write = time.monotonic()
                progress(f'已处理 {count} 帧，保留 {len(points):,} 点')
            if count >= MAX_FRAMES:
                break
    if not len(points):
        raise ValueError('有效画面不足，请选择更清晰、视角有变化的片段')
    publish()
