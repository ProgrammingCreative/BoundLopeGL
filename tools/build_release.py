#!/usr/bin/env python3
"""Build BoundLopeGL v1.6.0 platform releases.

The engine source is BoundLopeGL-draft6.py. For each platform this script:
  1. writes the platform-specific engine file with _BUILD_TARGET set
     (BoundLopeGL-v1.6.0-Windows.py / -Linux.py / -macOS.py in the repo root),
  2. assembles dist/BoundLopeGL-v1.6.0-<Platform>/ with the full shader/
     folder, extensions/, scenes/, docs and tools,
  3. zips the folder to dist/BoundLopeGL-v1.6.0-<Platform>.zip,
  4. writes dist/SHA256SUMS-v1.6.0.txt.

Usage (from the repository root):
    python tools/build_release.py
"""
import argparse
import hashlib
import re
import shutil
import zipfile
from pathlib import Path

VERSION = '1.6.0'
COMPUTE_SHADERS = [
    'boundlope-compute-Windows-Linux.glsl',
    'boundlope-present-vert-Windows-Linux.glsl',
    'boundlope-present-frag-Windows-Linux.glsl',
]
MACOS_SHADERS = [
    'boundlope-fragment-macOS.glsl',
    'boundlope-present-vert-macOS.glsl',
    'boundlope-present-frag-macOS.glsl',
]
TARGETS = {
    'Windows': {'target': 'windows', 'shaders': COMPUTE_SHADERS},
    'Linux': {'target': 'linux', 'shaders': COMPUTE_SHADERS},
    'macOS': {'target': 'macos', 'shaders': MACOS_SHADERS},
}


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def copy_file(src, dst):
    if not src.exists():
        raise FileNotFoundError('missing build input: %s' % src)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def build_engine_text(source, platform_tag, output_name):
    text = source
    pat = re.compile(r'^_BUILD_TARGET\s*=\s*None\s*$', re.M)
    if len(pat.findall(text)) != 1:
        raise RuntimeError('draft6 must contain exactly one "_BUILD_TARGET=None" line')
    text = pat.sub("_BUILD_TARGET=%r" % TARGETS[platform_tag]['target'], text, count=1)
    text = text.replace('BoundLopeGL-v1.6.0-Windows.py', output_name)
    compile(text, output_name, 'exec')
    return text


def build_zip(folder, zip_path):
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, 'w', compression=zipfile.ZIP_DEFLATED) as z:
        for p in sorted(folder.rglob('*')):
            if p.is_file():
                z.write(p, arcname=str(Path(folder.name) / p.relative_to(folder)))
    return zip_path


def main(argv=None):
    root = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser(description='Build BoundLopeGL platform releases')
    ap.add_argument('--version', default=VERSION)
    a = ap.parse_args(argv)
    version = a.version
    draft = root / 'BoundLopeGL-draft6.py'
    if not draft.exists():
        raise SystemExit('找不到源文件：%s' % draft)
    source = draft.read_text(encoding='utf-8')
    dist = root / 'dist'
    dist.mkdir(exist_ok=True)
    shader_root = root / 'shader'
    for name in COMPUTE_SHADERS + MACOS_SHADERS:
        if not (shader_root / name).exists():
            raise SystemExit('缺少着色器：shader/%s' % name)

    outputs = []
    for tag, meta in TARGETS.items():
        out_name = 'BoundLopeGL-v%s-%s.py' % (version, tag)
        text = build_engine_text(source, tag, out_name)
        root_engine = root / out_name
        root_engine.write_text(text, encoding='utf-8', newline='\n')
        outputs.append(root_engine)

        folder_name = 'BoundLopeGL-v%s-%s' % (version, tag)
        pkg = dist / folder_name
        if pkg.exists():
            shutil.rmtree(pkg)
        pkg.mkdir(parents=True)
        copy_file(root_engine, pkg / out_name)
        for s in COMPUTE_SHADERS + MACOS_SHADERS:
            copy_file(shader_root / s, pkg / 'shader' / s)
        ext_src = root / 'extensions'
        if ext_src.is_dir():
            for p in sorted(ext_src.rglob('*')):
                if p.is_file() and '__pycache__' not in p.parts and p.suffix not in ('.pyc', '.pyo'):
                    copy_file(p, pkg / 'extensions' / p.relative_to(ext_src))
        scenes_src = root / 'scenes'
        if scenes_src.is_dir():
            for p in sorted(scenes_src.rglob('*')):
                if p.is_file() and '__pycache__' not in p.parts:
                    copy_file(p, pkg / 'scenes' / p.relative_to(scenes_src))
        for f in ('requirements.txt', 'RELEASE_NOTES-v%s.md' % version, 'README.md', 'README-EnglishEdition.md'):
            if (root / f).exists():
                copy_file(root / f, pkg / f)
        for f in ('CROSS_PLATFORM.md', 'EXTENSIONS.md'):
            if (root / 'docs' / f).exists():
                copy_file(root / 'docs' / f, pkg / 'docs' / f)
        for f in ('check_shaders.py', 'bench.py'):
            if (root / 'tools' / f).exists():
                copy_file(root / 'tools' / f, pkg / 'tools' / f)
        if tag == 'macOS' and (root / 'tools' / 'macOS-smoke.py').exists():
            copy_file(root / 'tools' / 'macOS-smoke.py', pkg / 'tools' / 'macOS-smoke.py')
        zip_path = build_zip(pkg, dist / (folder_name + '.zip'))
        outputs.append(pkg)
        outputs.append(zip_path)
        print('built %-18s -> %s (%d shaders, %s)' % (
            out_name, pkg, len(COMPUTE_SHADERS + MACOS_SHADERS), zip_path.name))

    sums = dist / ('SHA256SUMS-v%s.txt' % version)
    lines = []
    for p in outputs:
        if p.is_file():
            lines.append('%s  %s' % (sha256_file(p), p.relative_to(root).as_posix()))
    for p in sorted(dist.glob('BoundLopeGL-v%s-*.zip' % version)):
        lines.append('%s  %s' % (sha256_file(p), p.relative_to(root).as_posix()))
    # de-dup while keeping order
    seen = set(); lines = [x for x in lines if not (x in seen or seen.add(x))]
    sums.write_text('\n'.join(lines) + '\n', encoding='utf-8', newline='\n')
    print('checksums -> %s' % sums.relative_to(root))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
