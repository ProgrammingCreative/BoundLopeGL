#!/usr/bin/env python3
"""Compile-check every platform shader pair in shader/.

Checks:
  * Windows/Linux GL 4.3 compute trace shader + present pass (compute backend)
  * macOS GL 4.1 fragment trace shader + present pass (fragment backend)

On macOS the 4.3 compute context is unavailable and is reported as SKIP.
Exit code is non-zero on the first FAIL (or if any required check fails).

Usage:
    python tools/check_shaders.py
    python tools/check_shaders.py --shader-dir shader
"""
import argparse
import sys
from pathlib import Path

COMPUTE_TRACE = 'boundlope-compute-Windows-Linux.glsl'
COMPUTE_PRESENT_VS = 'boundlope-present-vert-Windows-Linux.glsl'
COMPUTE_PRESENT_FS = 'boundlope-present-frag-Windows-Linux.glsl'
FRAG_TRACE = 'boundlope-fragment-macOS.glsl'
FRAG_PRESENT_VS = 'boundlope-present-vert-macOS.glsl'
FRAG_PRESENT_FS = 'boundlope-present-frag-macOS.glsl'


def _read(shader_dir, name):
    p = Path(shader_dir) / name
    if not p.exists():
        raise FileNotFoundError('missing shader: %s' % p)
    return p.read_text(encoding='utf-8')


def check_compute(shader_dir):
    import moderngl
    ctx = moderngl.create_standalone_context(require=430)
    try:
        prog = ctx.compute_shader(_read(shader_dir, COMPUTE_TRACE))
        present = ctx.program(vertex_shader=_read(shader_dir, COMPUTE_PRESENT_VS),
                              fragment_shader=_read(shader_dir, COMPUTE_PRESENT_FS))
        print('PASS compute trace + present (GL 4.3): %s' % ctx.info.get('GL_RENDERER', '?'))
        return prog, present
    finally:
        ctx.release()


def check_fragment(shader_dir):
    import moderngl
    ctx = moderngl.create_standalone_context(require=410)
    try:
        vs = _read(shader_dir, FRAG_PRESENT_VS)
        prog = ctx.program(vertex_shader=vs, fragment_shader=_read(shader_dir, FRAG_TRACE))
        present = ctx.program(vertex_shader=vs, fragment_shader=_read(shader_dir, FRAG_PRESENT_FS))
        print('PASS fragment trace + present (GL 4.1): %s' % ctx.info.get('GL_RENDERER', '?'))
        return prog, present
    finally:
        ctx.release()


def main(argv=None):
    root = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser(description='BoundLopeGL platform shader compiler check')
    ap.add_argument('--shader-dir', default=str(root / 'shader'))
    a = ap.parse_args(argv)

    failed = False
    try:
        check_fragment(a.shader_dir)
    except Exception as e:
        failed = True
        print('FAIL fragment backend: %s' % e)
    try:
        check_compute(a.shader_dir)
    except Exception as e:
        if sys.platform == 'darwin':
            print('SKIP compute backend on macOS (%s)' % str(e).splitlines()[0])
        else:
            failed = True
            print('FAIL compute backend: %s' % e)
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
