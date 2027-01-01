#!/usr/bin/env python3
"""Reproducible GPU frame-time benchmark for BoundLopeGL.

The renderer is loaded as-is (never modified). Each resolution gets its own
standalone OpenGL 4.3 context, loads the same scene/camera/flags, warms up
for a few seconds, then records GPU time with one GL_TIME_ELAPSED query
wrapping a short batch of render() calls. The median batch mean is reported.
q.elapsed is in nanoseconds in moderngl 5.x; milliseconds = q.elapsed / 1e6.

Resolutions are measured from high to low by default. On hybrid/integrated
GPUs the low-resolution tests are short enough that the clock/power state,
not the shader, decides the number: running 4K/2.8K first keeps the GPU at
boost clocks, so 480x300 and 640x400 land in the same 2000+/1300 fps class
the engine reaches during continuous use. Keep the default order (or pass
the resolutions high-to-low) if you want numbers comparable to the README.

Usage (from the repository root):
    python tools/bench.py
    python tools/bench.py --res 480x300 1920x1080 --frames 60
    python tools/bench.py --scene scenes/demo_big --engine BoundLopeGL-release-v1.5.2.py
"""
import argparse
import importlib.util
import os
import re
import statistics
import sys
import tempfile
import time
from pathlib import Path

# Keep numba cache out of the repository; engine import may warm it.
os.environ.setdefault('NUMBA_CACHE_DIR', tempfile.mkdtemp(prefix='boundlope_nb_'))

# High -> low: the heavy tests keep the GPU at boost clocks for the short ones.
DEFAULT_RES = ('3840x2160', '2880x1800', '1920x1080', '640x400', '480x300')


def find_engine(root):
    cands = []
    for p in Path(root).glob('BoundLopeGL-release-v*.py'):
        m = re.search(r'release-v(\d+)\.(\d+)\.(\d+)\.py$', p.name)
        if m:
            cands.append((tuple(int(x) for x in m.groups()), p))
    if not cands:
        raise SystemExit('没有找到 BoundLopeGL-release-v*.py，可用 --engine 指定')
    return sorted(cands)[-1][1]


def load_module(path):
    spec = importlib.util.spec_from_file_location('boundlope_bench_target', str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def parse_res(items):
    out = []
    for item in items:
        try:
            w, h = item.lower().replace('*', 'x').split('x')
            w, h = int(w), int(h)
        except ValueError:
            raise SystemExit('分辨率写法应为 宽x高，例如 1920x1080：%r' % item)
        if w < 8 or h < 4 or w % 8 or h % 4:
            raise SystemExit('渲染分辨率 %dx%d 不合法：宽要能被 8 整除、高能被 4 整除' % (w, h))
        out.append((w, h))
    return out


def bench_one(mod, scene_path, w, h, frames, rounds, warmup_sec):
    import moderngl
    import numpy as np

    ctx = moderngl.create_standalone_context(require=430)
    try:
        b = mod.load_scene(str(scene_path), w)
        eng = mod.make_engine(ctx, b, rw=w, rh=h)
        c, r = b['camera'], b['render']
        cam = [float(v) for v in c['pos']]
        yaw, pitch = float(c['yaw']), float(c['pitch'])
        sun = b['sun']
        ao = bool(r.get('ao', True))
        skip16 = bool(r.get('skip16', True))
        fl = float(r['fl'])
        args = (cam, yaw, pitch, 0, 0, sun, [], ao, skip16, fl)

        # Time-based warmup: short workloads (480x300) otherwise finish in
        # ~0.1s and get measured before the GPU clock/power state ramps up.
        t_warm = time.perf_counter()
        while time.perf_counter() - t_warm < warmup_sec:
            for _ in range(8):
                eng.render(*args)
            ctx.finish()  # keep the queue shallow so warmup lasts wall-clock ~= GPU time
        times = []
        for _ in range(rounds):
            q = ctx.query(time=True)
            with q:
                for _ in range(frames):
                    eng.render(*args)
            ctx.finish()
            times.append(q.elapsed / 1e6 / frames)  # ns -> ms per frame
        info = {
            'width': w, 'height': h, 'pixels': w * h,
            'median_ms': statistics.median(times),
            'min_ms': min(times),
            'stdev_ms': statistics.pstdev(times),
            'frames': frames, 'rounds': rounds, 'warmup_sec': warmup_sec,
            'camera': cam, 'yaw': yaw, 'pitch': pitch,
            'ao': ao, 'skip16': skip16,
            'sdf': bool(r.get('sdf', True)), 'pyr': bool(r.get('pyr', False)),
            'mip': bool(r.get('mip', True)),
            'view_dist': float(r.get('view_dist', mod.FARFOG)),
            'renderer': (ctx.info.get('GL_RENDERER') or 'unknown').strip(),
        }
        info['fps'] = 1000.0 / info['median_ms']
        return info
    finally:
        ctx.release()


def main(argv=None):
    root = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser(description='BoundLopeGL reproducible GPU benchmark')
    ap.add_argument('--engine', default=None, help='release .py（默认自动选最新 release-v*）')
    ap.add_argument('--scene', default=str(root / 'scenes' / 'demo_big'))
    ap.add_argument('--res', nargs='+', default=list(DEFAULT_RES), metavar='WxH')
    ap.add_argument('--frames', type=int, default=30, help='每次采样批次里的帧数')
    ap.add_argument('--rounds', type=int, default=5, help='采样批次数（取中位）')
    ap.add_argument('--warmup-seconds', type=float, default=3.0, help='每档分辨率采样前持续预热秒数')
    a = ap.parse_args(argv)

    engine = Path(a.engine).resolve() if a.engine else find_engine(root)
    scene = Path(a.scene).resolve()
    if not engine.exists():
        raise SystemExit('找不到引擎文件：%s' % engine)
    if not (scene.is_dir() or scene.exists()):
        raise SystemExit('找不到场景：%s' % scene)
    resolutions = parse_res(a.res)
    if a.frames < 1 or a.rounds < 1 or a.warmup_seconds < 0:
        raise SystemExit('--frames/--rounds 至少 1，--warmup-seconds 不能为负')

    mod = load_module(engine)
    print('engine: %s' % engine.name)
    print('scene:  %s' % scene)
    print('method: standalone GL context, GL_TIME_ELAPSED around %d x %d render() calls, '
          'median of %d batches after %.1fs warmup' % (a.frames, a.rounds, a.rounds, a.warmup_seconds))
    print()
    rows = []
    for i, (w, h) in enumerate(resolutions):
        r = bench_one(mod, scene, w, h, a.frames, a.rounds, a.warmup_seconds)
        if i == 0:
            print('renderer: %s' % r['renderer'])
            print('camera: pos=%s yaw=%s pitch=%s | ao=%s skip16=%s sdf=%s pyr=%s mip=%s view_dist=%s'
                  % (r['camera'], r['yaw'], r['pitch'], r['ao'], r['skip16'],
                     r['sdf'], r['pyr'], r['mip'], r['view_dist']))
            print()
        rows.append(r)
        print('  %-10s %8.3f ms  %7.1f fps  (min %.3f ms)' % (
            '%dx%d' % (w, h), r['median_ms'], r['fps'], r['min_ms']), flush=True)

    print()
    print('| Resolution | Pixels | Median frame | FPS |')
    print('|---|---:|---:|---:|')
    for r in sorted(rows, key=lambda x: x['pixels']):
        print('| %d×%d | %s | %.3f ms | %.1f |' % (
            r['width'], r['height'], format(r['pixels'], ','), r['median_ms'], r['fps']))


if __name__ == '__main__':
    main()
