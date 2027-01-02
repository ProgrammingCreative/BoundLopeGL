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
    python tools/bench.py --scene scenes/demo_big --engine BoundLopeGL-v1.6.0-Windows.py
    python tools/bench.py --backend fragment --engine BoundLopeGL-v1.6.0-macOS.py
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
    """优先选最新的平台发布文件 BoundLopeGL-vX.Y.Z-<Platform>.py，其次旧 release-v*，再退回 draft6。"""
    tag = 'macOS' if sys.platform == 'darwin' else ('Windows' if sys.platform.startswith('win') else 'Linux')
    pat_new = re.compile(r'^BoundLopeGL-v(\d+)\.(\d+)\.(\d+)-(Windows|Linux|macOS)\.py$')
    cands = []
    for p in Path(root).glob('BoundLopeGL-v*.py'):
        m = pat_new.match(p.name)
        if m:
            ver = tuple(int(x) for x in m.groups()[:3])
            cands.append((ver, 1 if m.group(4) == tag else 0, p))
    if cands:
        cands.sort(key=lambda t: (t[0], t[1], t[2].name))
        return cands[-1][2]
    old = []
    for p in Path(root).glob('BoundLopeGL-release-v*.py'):
        m = re.search(r'release-v(\d+)\.(\d+)\.(\d+)\.py$', p.name)
        if m:
            old.append((tuple(int(x) for x in m.groups()), p))
    if old:
        return sorted(old)[-1][1]
    draft = Path(root) / 'BoundLopeGL-draft6.py'
    if draft.exists():
        return draft
    raise SystemExit('没有找到 BoundLopeGL-v*.py / release-v*.py，可用 --engine 指定')

def load_module(path):
    name = 'boundlope_bench_target'
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod          # numba 缓存反序列化需要按名字找到模块
    spec.loader.exec_module(mod)
    return mod


def parse_res(items, backend='compute'):
    out = []
    for item in items:
        try:
            w, h = item.lower().replace('*', 'x').split('x')
            w, h = int(w), int(h)
        except ValueError:
            raise SystemExit('分辨率写法应为 宽x高，例如 1920x1080：%r' % item)
        if w < 1 or h < 1:
            raise SystemExit('渲染分辨率 %dx%d 不合法' % (w, h))
        if backend == 'compute' and (w < 8 or h < 4 or w % 8 or h % 4):
            raise SystemExit('compute 后端渲染分辨率 %dx%d 不合法：宽要能被 8 整除、高能被 4 整除' % (w, h))
        out.append((w, h))
    return out


def bench_one(mod, scene_path, w, h, frames, rounds, warmup_sec, backend='compute', shader_dir=None):
    import moderngl

    ctx = moderngl.create_standalone_context(require=(410 if backend == 'fragment' else 430))
    try:
        b = mod.load_scene(str(scene_path), w)
        eng = mod.make_engine(ctx, b, rw=w, rh=h, backend=backend, shader_dir=shader_dir)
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
            'backend': eng.backend,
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
    ap.add_argument('--backend', choices=('auto', 'compute', 'fragment'), default='auto', help='auto / compute / fragment')
    ap.add_argument('--shader-dir', default=None, help='shader/ 目录（默认程序旁或当前目录）')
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
    mod = load_module(engine)
    if a.backend == 'auto':
        backend = mod._default_backend() if hasattr(mod, '_default_backend') else 'compute'
    else:
        backend = a.backend
    resolutions = parse_res(a.res, backend)
    if a.frames < 1 or a.rounds < 1 or a.warmup_seconds < 0:
        raise SystemExit('--frames/--rounds 至少 1，--warmup-seconds 不能为负')

    print('engine: %s  [backend=%s]' % (engine.name, backend))
    print('scene:  %s' % scene)
    print('method: standalone GL context, GL_TIME_ELAPSED around %d x %d render() calls, '
          'median of %d batches after %.1fs warmup' % (a.frames, a.rounds, a.rounds, a.warmup_seconds))
    print()
    rows = []
    for i, (w, h) in enumerate(resolutions):
        r = bench_one(mod, scene, w, h, a.frames, a.rounds, a.warmup_seconds, backend=backend, shader_dir=a.shader_dir)
        if i == 0:
            print('renderer: %s' % r['renderer'])
            print('camera: pos=%s yaw=%s pitch=%s | ao=%s skip16=%s sdf=%s pyr=%s mip=%s view_dist=%s backend=%s'
                  % (r['camera'], r['yaw'], r['pitch'], r['ao'], r['skip16'],
                     r['sdf'], r['pyr'], r['mip'], r['view_dist'], r['backend']))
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
