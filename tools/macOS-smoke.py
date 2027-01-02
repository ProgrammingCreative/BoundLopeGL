#!/usr/bin/env python3
"""Run the macOS GL 4.1 fragment backend smoke test and collect a report.

Run this on the Mac after cloning / pulling the repository:

    python tools/macOS-smoke.py
    python tools/macOS-smoke.py --scene scenes/demo --res 640 400 --frames 60

Outputs (in the repository root by default, or --out-dir):
    macos-smoke-report.txt   GL info, engine/shader files, FPS, checksum, errors
    macos-smoke-report.png   the rendered frame

This script never modifies the engine or shader files.
"""
import argparse
import hashlib
import importlib.util
import os
import platform
import re
import sys
import tempfile
import time
import traceback
from pathlib import Path

os.environ.setdefault('NUMBA_CACHE_DIR', tempfile.mkdtemp(prefix='boundlope_mac_'))


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def find_engine(root):
    cands = []
    for p in root.glob('BoundLopeGL-v*-macOS.py'):
        m = re.match(r'BoundLopeGL-v(\d+)\.(\d+)\.(\d+)-macOS\.py$', p.name)
        if m:
            cands.append((tuple(int(x) for x in m.groups()), p))
    if cands:
        return sorted(cands)[-1][1]
    for p in (root / 'BoundLopeGL-draft6.py',):
        if p.exists():
            return p
    raise SystemExit('找不到 macOS 版引擎（BoundLopeGL-v*-macOS.py 或 BoundLopeGL-draft6.py）')


def load_module(path):
    name = 'boundlope_macos_smoke_target'
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def main(argv=None):
    root = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser(description='BoundLopeGL macOS GL 4.1 smoke test')
    ap.add_argument('--engine', default=None, help='macOS engine .py (default: latest BoundLopeGL-v*-macOS.py)')
    ap.add_argument('--scene', default=None, help='scene dir (default: scenes/demo_big if present)')
    ap.add_argument('--shader-dir', default=None)
    ap.add_argument('--res', nargs=2, type=int, default=(640, 400), metavar=('W', 'H'))
    ap.add_argument('--frames', type=int, default=60)
    ap.add_argument('--warmup-seconds', type=float, default=1.0)
    ap.add_argument('--out-dir', default=str(root))
    a = ap.parse_args(argv)

    out_dir = Path(a.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / 'macos-smoke-report.txt'
    png_path = out_dir / 'macos-smoke-report.png'
    engine = Path(a.engine).resolve() if a.engine else find_engine(root)
    scene = Path(a.scene).resolve() if a.scene else (
        root / 'scenes' / 'demo_big' if (root / 'scenes' / 'demo_big').exists()
        else root / 'scenes' / 'demo')
    w, h = int(a.res[0]), int(a.res[1])

    lines = []
    def log(msg=''):
        lines.append(str(msg))
        print(msg, flush=True)

    log('BoundLopeGL macOS smoke report')
    log('time: %s' % time.strftime('%Y-%m-%d %H:%M:%S'))
    log('platform: %s' % platform.platform())
    log('python: %s' % sys.version.replace('\n', ' '))
    log('engine: %s' % engine)
    log('scene: %s' % scene)
    log('resolution: %dx%d' % (w, h))
    ok = False
    try:
        import moderngl
        mod = load_module(engine)
        log('moderngl: %s' % getattr(moderngl, '__version__', '?'))
        ctx = moderngl.create_standalone_context(require=410)
        info = ctx.info
        log('gl_version: %s' % info.get('GL_VERSION'))
        log('gl_renderer: %s' % info.get('GL_RENDERER'))
        log('gl_vendor: %s' % info.get('GL_VENDOR'))
        log('gl_context: require=410')

        shader_dir = mod._resolve_shader_dir(a.shader_dir) if hasattr(mod, '_resolve_shader_dir') else str(root / 'shader')
        log('shader_dir: %s' % shader_dir)
        for f in sorted(Path(shader_dir).glob('*.glsl')):
            if 'macOS' in f.name:
                log('shader %s sha256=%s' % (f.name, sha256(f)))

        b = mod.load_scene(str(scene), w)
        eng = mod.make_engine(ctx, b, rw=w, rh=h, shader_dir=a.shader_dir, backend='fragment')
        log('backend: %s' % eng.backend)
        log('engine_compile: PASS')

        # Also compile the present pass (fullscreen triangle) to cover all 3 macOS shader files.
        try:
            blit = mod._Blit(ctx, shader_dir, backend='fragment')
            log('present_compile: PASS')
            if blit is not None:
                blit.release()
        except Exception as e:
            log('present_compile: FAIL: %s' % e)
            raise

        c, r = b['camera'], b['render']
        args = (c['pos'], float(c['yaw']), float(c['pitch']), 0, 0, b['sun'], [],
                bool(r.get('ao', True)), bool(r.get('skip16', True)), float(r['fl']))
        t_warm = time.perf_counter()
        while time.perf_counter() - t_warm < max(0.0, a.warmup_seconds):
            for _ in range(4):
                eng.render(*args)
            ctx.finish()
        t0 = time.perf_counter()
        for _ in range(max(1, a.frames)):
            eng.render(*args)
            ctx.finish()
        elapsed = time.perf_counter() - t0
        fps = max(1, a.frames) / max(elapsed, 1e-9)
        ms = elapsed * 1000.0 / max(1, a.frames)
        out = eng.read().copy()
        checksum = int(out.astype('uint64').sum())
        log('frames: %d  elapsed: %.3fs  avg_frame: %.3f ms  fps: %.2f' % (max(1, a.frames), elapsed, ms, fps))
        log('rgb_shape: %r  checksum: %d  sample_center: %s' % (out.shape, checksum, out[w // 2, h // 2].tolist()))
        log('depth_center: %.3f' % float(eng.dep[w // 2, h // 2]))

        try:
            from PIL import Image
            import numpy as np
            rgb = out.transpose(1, 0, 2)[::-1, :, :]       # (rw,rh,3) bottom-left -> top-left image
            Image.fromarray(np.ascontiguousarray(rgb)).save(png_path)
            log('screenshot: %s' % png_path)
        except Exception as e:
            log('screenshot_failed: %s' % e)

        log('RESULT: PASS')
        ok = True
        try:
            eng.release()
        except Exception:
            pass
        ctx.release()
    except Exception:
        log('RESULT: FAIL')
        log(traceback.format_exc())
    report_path.write_text('\n'.join(lines) + '\n', encoding='utf-8', newline='\n')
    print('report written: %s' % report_path)
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
