# -*- coding: utf-8 -*-
"""生成 scenes/mc：原版风格的 16x16 原创像素贴图 + blocks.json + scene.json + world.npy

贴图全部由本脚本程序生成（原创像素画，不搬 Mojang 的原版素材）；方块 id/名字跟
MineCraft.py 的 BLOCK_NAMES 一一对应；world.npy 调用 MineCraft.py 的地形生成器导出。
    python tools/make_mc_scene.py
"""
import os, sys, json
import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                       # ...\Desktop\GitHub
OUT = os.environ.get('MC_SCENE', os.path.join(os.path.dirname(ROOT), 'Python3.14', 'scenes', 'mc'))
TEX = os.path.join(OUT, 'tex')
os.makedirs(TEX, exist_ok=True)


def R(seed):
    return np.random.default_rng(seed)


def U8(a):
    return np.clip(np.rint(a), 0, 255).astype(np.uint8)


def pack(rgb, alpha=None):
    rgb = U8(rgb)
    a = np.full((16, 16), 255, np.uint8) if alpha is None else U8(alpha)
    return np.dstack([rgb, a])


def save(name, img):
    Image.fromarray(img, 'RGBA').save(os.path.join(TEX, name))


# ---------- 基础材质 ----------
def t_dirt():
    n = R(3).integers(-13, 14, (16, 16))
    rgb = np.array([134, 96, 67], float) + n[..., None]
    r = R(33)
    m = r.random((16, 16)) < 0.07; rgb[m] = (104, 74, 50)
    m = r.random((16, 16)) < 0.05; rgb[m] = (158, 116, 84)
    return pack(rgb)


def t_grass_top():
    r = R(4)
    rgb = np.array([95, 159, 53], float) + r.integers(-12, 13, (16, 16))[..., None]
    m = r.random((16, 16)) < 0.08; rgb[m] = (128, 190, 70)
    m = r.random((16, 16)) < 0.07; rgb[m] = (70, 126, 40)
    return pack(rgb)


def t_grass_side():
    img = t_dirt(); rgb = img[:, :, :3].astype(float)
    r = R(5)
    g = np.array([95, 159, 53], float) + r.integers(-10, 11, (16, 16))[..., None]
    edge = 3 + (r.random(16) < 0.6).astype(int) + (r.random(16) < 0.3).astype(int)
    for x in range(16):
        rgb[:edge[x], x] = g[:edge[x], x]
    img[:, :, :3] = U8(rgb)
    return img


def _stone_rgb(seed=6):
    r = R(seed)
    low = r.random((8, 8)).repeat(2, 0).repeat(2, 1)
    hi = r.random((16, 16))
    v = 0.55 * low + 0.45 * hi
    rgb = np.array([124, 124, 124], float) + (v - 0.5)[..., None] * 30.0
    m = r.random((16, 16)) < 0.07; rgb[m] -= 14
    return rgb


def t_stone():
    return pack(_stone_rgb(6))


def _voronoi(nx, ny, seed, jit=0.55):
    r = R(seed); pts = []
    for j in range(ny):
        for i in range(nx):
            pts.append(((i + 0.5 + (r.random() - 0.5) * jit) / nx * 16,
                        (j + 0.5 + (r.random() - 0.5) * jit) / ny * 16))
    yy, xx = np.mgrid[0:16, 0:16]
    d = np.array([np.hypot(xx + 0.5 - px, yy + 0.5 - py) for px, py in pts])
    s = np.sort(d, axis=0)
    return d.argmin(0), s[0], s[1], len(pts)


def _cobble_rgb(seed=7, mortar=1.25, base=(132, 132, 134)):
    idx, d1, d2, n = _voronoi(3, 3, seed)
    r = R(seed + 50)
    cellcol = np.array(base, float) + (r.random((n, 1)) - 0.5) * 34
    rgb = cellcol[idx] + r.integers(-7, 8, (16, 16))[..., None]
    rgb[(d2 - d1) < mortar] = [76, 76, 80]
    return rgb


def t_cobblestone():
    return pack(_cobble_rgb(7))


def t_roundstone():
    idx, d1, d2, n = _voronoi(4, 4, 31, 0.5)
    r = R(31 + 50)
    cellcol = np.array((140, 134, 126), float) + (r.random((n, 1)) - 0.5) * 30
    rgb = cellcol[idx] + r.integers(-6, 7, (16, 16))[..., None]
    rgb[(d2 - d1) < 0.95] = [86, 80, 76]
    return pack(rgb)


def t_mossy_cobble():
    rgb = _cobble_rgb(7)
    r = R(77)
    _, d1, d2, n = _voronoi(3, 3, 7)
    mortar = (d2 - d1) < 1.25
    m = (mortar & (r.random((16, 16)) < 0.65)) | ((r.random((16, 16)) < 0.25))
    g = np.array([92, 128, 52], float) + r.integers(-12, 13, (16, 16))[..., None]
    rgb[m] = g[m]
    return pack(rgb)


def t_brick():
    r = R(11); rgb = np.zeros((16, 16, 3), float)
    for y in range(16):
        row = y // 4; off = (row % 2) * 4
        for x in range(16):
            if y % 4 == 3 or ((x + off) % 8) == 7:
                rgb[y, x] = (176, 168, 156)
            else:
                k = (x + off) // 8 + row * 2
                rgb[y, x] = np.array([152, 80, 64], float) + (k % 3 - 1) * 6 + r.integers(-7, 8)
    return pack(rgb)


def t_sand():
    r = R(12)
    rgb = np.array([219, 207, 163], float) + r.integers(-8, 9, (16, 16))[..., None]
    m = r.random((16, 16)) < 0.08; rgb[m] = (203, 187, 140)
    return pack(rgb)


def t_gravel():
    idx, d1, d2, n = _voronoi(5, 4, 13, 0.7)
    r = R(63)
    pal = np.array([[128, 127, 126], [148, 142, 134], [108, 104, 100], [138, 126, 112], [120, 118, 116]], float)
    rgb = pal[r.integers(0, 5, n)][idx] + r.integers(-6, 7, (16, 16))[..., None]
    return pack(rgb)


def t_clay():
    r = R(14)
    return pack(np.array([158, 164, 176], float) + r.integers(-6, 7, (16, 16))[..., None])


def t_snow():
    r = R(15)
    rgb = np.array([240, 245, 250], float) + r.integers(-5, 6, (16, 16))[..., None]
    m = r.random((16, 16)) < 0.12; rgb[m] = (224, 234, 246)
    return pack(rgb)


def t_ice():
    r = R(20); yy, xx = np.mgrid[0:16, 0:16]
    rgb = np.array([148, 192, 238], float) + r.integers(-7, 8, (16, 16))[..., None]
    st = ((xx + yy) % 16) < 2
    rgb[st] = np.array([192, 224, 250], float) + r.integers(-4, 5, (16, 16, 1))[st]
    return pack(rgb, np.full((16, 16), 215))


def t_water():
    r = R(16); yy, xx = np.mgrid[0:16, 0:16]
    w = np.sin(xx * 0.9 + yy * 0.7) + np.sin(xx * 0.45 - yy * 0.9 + 1.3)
    v = (w + 2.0) / 4.0
    rgb = np.array([48, 98, 172], float) + v[..., None] * np.array([30, 46, 62], float) + r.integers(-4, 5, (16, 16))[..., None]
    return pack(rgb)


def t_lava():
    r = R(17)
    low = r.random((8, 8)).repeat(2, 0).repeat(2, 1); fine = r.random((16, 16))
    v = 0.65 * low + 0.35 * fine
    rgb = np.zeros((16, 16, 3), float)
    rgb[v < 0.35] = [196, 54, 12]
    rgb[(v >= 0.35) & (v < 0.60)] = [232, 96, 20]
    rgb[(v >= 0.60) & (v < 0.82)] = [250, 152, 32]
    rgb[v >= 0.82] = [255, 214, 80]
    rgb += r.integers(-6, 7, (16, 16, 1))
    return pack(rgb)


def t_fire():
    r = R(18); rgb = np.zeros((16, 16, 3), float); a = np.zeros((16, 16), float)
    for x in range(16):
        top = int(np.floor(4.0 + 3.0 * abs(np.sin(x * 0.85 + 0.4)) + r.random() * 2.5))
        for y in range(top, 16):
            t = (y - top) / max(1, 15 - top)
            a[y, x] = 255
            if t < 0.35:
                c = [232, 86, 22]
            elif t < 0.70:
                c = [252, 146, 32]
            else:
                c = [255, 222, 110]
            rgb[y, x] = np.array(c, float) + r.integers(-5, 6)
    return pack(rgb, a)


def t_glass():
    rgb = np.empty((16, 16, 3), float); a = np.empty((16, 16), float)
    rgb[:] = [186, 226, 240]; a[:] = 48
    rgb[0, :] = rgb[15, :] = rgb[:, 0] = rgb[:, 15] = [208, 238, 248]
    a[0, :] = a[15, :] = a[:, 0] = a[:, 15] = 235
    for k in range(5):
        x, y = 2 + k, 8 - k
        rgb[y, x] = [240, 250, 255]; a[y, x] = 150
    return pack(rgb, a)


def t_podzol_top():
    r = R(23)
    rgb = np.array([112, 78, 48], float) + r.integers(-10, 11, (16, 16))[..., None]
    low = r.random((8, 8)).repeat(2, 0).repeat(2, 1)
    m = low > 0.55
    rgb[m] = np.array([100, 128, 58], float) + r.integers(-10, 11, (16, 16, 1))[m]
    return pack(rgb)


def t_podzol_side():
    img = t_dirt(); rgb = img[:, :, :3].astype(float); r = R(24)
    top = 2 + (r.random(16) < 0.5).astype(int) + (r.random(16) < 0.3).astype(int)
    c = np.array([150, 104, 58], float) + r.integers(-8, 9, (16, 16))[..., None]
    for x in range(16):
        rgb[:top[x], x] = c[:top[x], x]
    return pack(rgb)


def t_moss():
    r = R(25)
    rgb = np.array([92, 128, 52], float) + r.integers(-12, 13, (16, 16))[..., None]
    m = r.random((16, 16)) < 0.12; rgb[m] = (118, 154, 66)
    m = r.random((16, 16)) < 0.10; rgb[m] = (70, 102, 40)
    return pack(rgb)


def _speckle(base, light, dark, seed, pl=0.14, pd=0.14):
    r = R(seed)
    rgb = np.array(base, float) + r.integers(-7, 8, (16, 16))[..., None]
    m = r.random((16, 16)) < pl; rgb[m] = np.array(light, float) + r.integers(-5, 6, (16, 16, 1))[m]
    m = r.random((16, 16)) < pd; rgb[m] = np.array(dark, float) + r.integers(-5, 6, (16, 16, 1))[m]
    return rgb


def t_granite():
    return pack(_speckle((154, 108, 92), (208, 186, 176), (110, 72, 58), 26, 0.16, 0.14))


def t_diorite():
    return pack(_speckle((186, 186, 190), (226, 226, 230), (128, 128, 138), 27, 0.16, 0.16))


def t_andesite():
    return pack(_speckle((136, 136, 138), (162, 162, 168), (108, 108, 114), 28, 0.16, 0.16))


def t_basalt():
    r = R(29); rgb = np.zeros((16, 16, 3), float)
    for x in range(16):
        col = np.array([78, 80, 87], float) + (r.random() - 0.5) * 20
        for y in range(16):
            rgb[y, x] = col + r.integers(-5, 6)
    m = r.random((16, 16)) < 0.07; rgb[m] = (108, 110, 118)
    return pack(rgb)


def t_limestone():
    r = R(30); rgb = np.zeros((16, 16, 3), float)
    for y in range(16):
        row = np.array([192, 182, 152], float) + ((y % 4) - 1.5) * 4
        for x in range(16):
            rgb[y, x] = row + r.integers(-7, 8)
    m = r.random((16, 16)) < 0.05; rgb[m] = (168, 158, 128)
    return pack(rgb)


def t_tuff():
    return pack(_speckle((106, 114, 100), (132, 140, 122), (80, 88, 76), 31, 0.16, 0.16))


def t_obsidian():
    r = R(32)
    rgb = np.array([26, 20, 44], float) + r.integers(-4, 5, (16, 16))[..., None]
    m = r.random((16, 16)) < 0.10; rgb[m] = (76, 50, 122)
    m = r.random((16, 16)) < 0.12; rgb[m] = (14, 10, 26)
    return pack(rgb)


def _log_side(base, dark, seed, dashes=0, notch=0.20):
    r = R(seed); rgb = np.zeros((16, 16, 3), float)
    base = np.array(base, float); dark = np.array(dark, float)
    for x in range(16):
        col = base + (r.random() - 0.5) * 14
        for y in range(16):
            rgb[y, x] = dark + r.integers(-6, 7) if r.random() < notch else col + r.integers(-5, 6)
    for _ in range(dashes):
        y = int(r.integers(1, 15)); x0 = int(r.integers(0, 12)); w = int(r.integers(2, 5))
        rgb[y:y + 2, x0:x0 + w] = dark + r.integers(-6, 7, (2, w, 1))
    return rgb


def _log_top(bark, c1, c2, seed):
    r = R(seed); yy, xx = np.mgrid[0:16, 0:16]
    d = np.hypot(xx - 7.5, yy - 7.5) + r.random((16, 16)) * 0.25
    ring = (d * 0.85).astype(int) % 2
    rgb = np.where(ring[..., None] == 0, np.array(c1, float), np.array(c2, float)) + r.integers(-5, 6, (16, 16, 1))
    bd = np.maximum(abs(xx - 7.5), abs(yy - 7.5)) >= 7.0
    rgb[bd] = np.array(bark, float) + r.integers(-6, 7, (16, 16, 1))[bd]
    return pack(rgb)


def _leaves(c1, c2, c3, seed, hole=0.20):
    r = R(seed)
    low = r.random((8, 8)).repeat(2, 0).repeat(2, 1)
    fine = r.random((16, 16))
    v = 0.6 * low + 0.4 * fine
    rgb = np.zeros((16, 16, 3), float)
    rgb[v < 0.38] = c1
    rgb[(v >= 0.38) & (v < 0.70)] = c2
    rgb[v >= 0.70] = c3
    rgb += r.integers(-6, 7, (16, 16, 1))
    a = np.where(r.random((16, 16)) < hole, 0, 255)
    return pack(rgb, a)


def t_ore(color, hi, seed, nblob=5):
    rgb = _stone_rgb(6)
    r = R(seed)
    for _ in range(nblob):
        cx, cy = int(r.integers(1, 15)), int(r.integers(1, 15))
        for _k in range(int(r.integers(3, 6))):
            x = min(15, max(0, cx + int(r.integers(-1, 2))))
            y = min(15, max(0, cy + int(r.integers(-1, 2))))
            c = np.array(color, float) + (hi if r.random() < 0.35 else 0) + r.integers(-8, 9)
            rgb[y, x] = c
    return pack(rgb)


def t_sheep_face():
    a = np.full((16, 16, 3), 235, float)
    a[4:8, 4:6] = (30, 30, 30)
    a[4:8, 10:12] = (30, 30, 30)
    a[11:13, 6:10] = (220, 140, 140)
    return pack(a)


TEXTURES = {
    'dirt.png': t_dirt, 'grass_top.png': t_grass_top, 'grass_side.png': t_grass_side,
    'stone.png': t_stone, 'cobblestone.png': t_cobblestone, 'round_stone.png': t_roundstone,
    'mossy_cobble.png': t_mossy_cobble, 'brick.png': t_brick, 'sand.png': t_sand,
    'gravel.png': t_gravel, 'clay.png': t_clay, 'snow.png': t_snow, 'ice.png': t_ice,
    'water.png': t_water, 'lava.png': t_lava, 'fire.png': t_fire, 'glass.png': t_glass,
    'podzol_top.png': t_podzol_top, 'podzol_side.png': t_podzol_side, 'moss.png': t_moss,
    'granite.png': t_granite, 'diorite.png': t_diorite, 'andesite.png': t_andesite,
    'basalt.png': t_basalt, 'limestone.png': t_limestone, 'tuff.png': t_tuff,
    'obsidian.png': t_obsidian,
    'wood_side.png': lambda: pack(_log_side((104, 78, 46), (82, 60, 34), 40, 0)),
    'wood_top.png': lambda: _log_top((102, 78, 48), (176, 142, 96), (140, 108, 70), 41),
    'birch_side.png': lambda: pack(_log_side((216, 210, 198), (60, 58, 54), 42, dashes=6, notch=0.03)),
    'birch_top.png': lambda: _log_top((210, 204, 190), (222, 214, 190), (196, 184, 156), 43),
    'spruce_side.png': lambda: pack(_log_side((70, 50, 30), (50, 35, 20), 44, notch=0.24)),
    'spruce_top.png': lambda: _log_top((62, 44, 26), (128, 104, 74), (100, 80, 54), 45),
    'cherry_side.png': lambda: pack(_log_side((88, 54, 62), (60, 36, 44), 46, notch=0.22)),
    'cherry_top.png': lambda: _log_top((80, 50, 58), (196, 150, 158), (158, 114, 122), 47),
    'leaf.png': lambda: _leaves((58, 112, 38), (72, 132, 46), (46, 95, 30), 50),
    'birch_leaf.png': lambda: _leaves((110, 160, 70), (128, 178, 82), (92, 140, 58), 51),
    'spruce_leaf.png': lambda: _leaves((40, 84, 52), (52, 100, 62), (32, 70, 42), 52),
    'cherry_leaf.png': lambda: _leaves((235, 170, 205), (245, 190, 220), (220, 148, 188), 53),
    'coal_ore.png': lambda: t_ore((38, 38, 40), 14, 60),
    'iron_ore.png': lambda: t_ore((214, 178, 140), 24, 61),
    'copper_ore.png': lambda: t_ore((196, 120, 70), 40, 62),
    'gold_ore.png': lambda: t_ore((250, 216, 72), 16, 63),
    'redstone_ore.png': lambda: t_ore((196, 40, 36), 30, 64),
    'diamond_ore.png': lambda: t_ore((92, 220, 224), 28, 65),
    'sheep_face.png': t_sheep_face,
}

BLOCKS = [
    (1, 'grass', dict(top='tex/grass_top.png', side='tex/grass_side.png', bottom='tex/dirt.png')),
    (2, 'stone', dict(tex='tex/stone.png')),
    (3, 'soil', dict(tex='tex/dirt.png')),
    (4, 'wood', dict(top='tex/wood_top.png', side='tex/wood_side.png', bottom='tex/wood_top.png')),
    (5, 'glass', dict(tex='tex/glass.png')),
    (6, 'sand', dict(tex='tex/sand.png')),
    (7, 'brick', dict(tex='tex/brick.png')),
    (8, 'roundstone', dict(tex='tex/round_stone.png')),
    (9, 'leaf', dict(tex='tex/leaf.png')),
    (10, 'birchwood', dict(top='tex/birch_top.png', side='tex/birch_side.png', bottom='tex/birch_top.png')),
    (11, 'birchleaf', dict(tex='tex/birch_leaf.png')),
    (12, 'sprucewood', dict(top='tex/spruce_top.png', side='tex/spruce_side.png', bottom='tex/spruce_top.png')),
    (13, 'spruceleaf', dict(tex='tex/spruce_leaf.png')),
    (14, 'cherrywood', dict(top='tex/cherry_top.png', side='tex/cherry_side.png', bottom='tex/cherry_top.png')),
    (15, 'cherryleaf', dict(tex='tex/cherry_leaf.png')),
    (16, 'water', dict(tex='tex/water.png')),
    (17, 'lava', dict(tex='tex/lava.png', light=14)),
    (18, 'fire', dict(tex='tex/fire.png', light=15)),
    (19, 'snow', dict(tex='tex/snow.png')),
    (20, 'ice', dict(tex='tex/ice.png')),
    (21, 'gravel', dict(tex='tex/gravel.png')),
    (22, 'clay', dict(tex='tex/clay.png')),
    (23, 'podzol', dict(top='tex/podzol_top.png', side='tex/podzol_side.png', bottom='tex/dirt.png')),
    (24, 'mossycobble', dict(tex='tex/mossy_cobble.png')),
    (25, 'moss', dict(tex='tex/moss.png')),
    (26, 'granite', dict(tex='tex/granite.png')),
    (27, 'diorite', dict(tex='tex/diorite.png')),
    (28, 'andesite', dict(tex='tex/andesite.png')),
    (29, 'basalt', dict(tex='tex/basalt.png')),
    (30, 'limestone', dict(tex='tex/limestone.png')),
    (31, 'tuff', dict(tex='tex/tuff.png')),
    (32, 'obsidian', dict(tex='tex/obsidian.png')),
    (33, 'cobblestone', dict(tex='tex/cobblestone.png')),
    (34, 'coal_ore', dict(tex='tex/coal_ore.png')),
    (35, 'iron_ore', dict(tex='tex/iron_ore.png')),
    (36, 'copper_ore', dict(tex='tex/copper_ore.png')),
    (37, 'gold_ore', dict(tex='tex/gold_ore.png')),
    (38, 'redstone_ore', dict(tex='tex/redstone_ore.png')),
    (39, 'diamond_ore', dict(tex='tex/diamond_ore.png')),
]


def write_assets():
    for name, fn in TEXTURES.items():
        save(name, fn())
    blocks = {'face': 'tex/sheep_face.png',
              'blocks': [dict(id=i, name=n, **faces) for i, n, faces in BLOCKS]}
    json.dump(blocks, open(os.path.join(OUT, 'blocks.json'), 'w', encoding='utf-8'), indent=1, ensure_ascii=False)
    scene = {
        'world': {'source': 'world.npy'},
        'camera': {'pos': [64.0, 55.0, 64.0], 'yaw': 0.0, 'pitch': 0.30},
        'sun': {'dir': [0.4, -0.8, 0.3]},
        'render': {'fov': 72, 'ao': True, 'skip16': True, 'sdf': True, 'pyr': False, 'mip': True},
    }
    json.dump(scene, open(os.path.join(OUT, 'scene.json'), 'w', encoding='utf-8'), indent=2)
    print('assets written:', len(TEXTURES), 'textures,', len(BLOCKS), 'blocks ->', OUT)


def build_world():
    """调用 MineCraft.py 的地形生成器导出当前窗口的地形到 world.npy。"""
    import importlib.util
    game = os.environ.get('MC_GAME', os.path.join(os.path.dirname(ROOT), 'Python3.14', 'MineCraft.py'))
    sp = importlib.util.spec_from_file_location('mc_game', game)
    mc = importlib.util.module_from_spec(sp); sp.loader.exec_module(mc)
    WX, WY, WZ, CH, VC = mc.WX, mc.WY, mc.WZ, mc.CHUNK, mc.VIEW_C
    W = np.zeros((WX, WY, WZ), np.uint8)
    OX = -(VC // 2) * CH; OZ = OX
    for cx in range(OX // CH, OX // CH + VC):
        for cz in range(OZ // CH, OZ // CH + VC):
            c = mc.gen_chunk(cx, cz, mc.SEED)
            lx = cx * CH - OX; lz = cz * CH - OZ
            W[lx:lx + CH, :, lz:lz + CH] = c
    # MineCraft.py 的 y 轴向下（y=0 是天空），BoundLopeGL 场景是 y 轴向上：落盘前翻一下
    Wu = np.ascontiguousarray(W[:, ::-1, :])
    p = os.path.join(OUT, 'world.npy')
    np.save(p, Wu)
    col = Wu[WX // 2, :, WZ // 2]
    top = int(np.nonzero(col)[0].max()) if np.nonzero(col)[0].size else WY // 2
    sp2 = os.path.join(OUT, 'scene.json')
    cfg = json.load(open(sp2, encoding='utf-8'))
    cfg['camera']['pos'] = [float(WX // 2), float(min(WY - 2, top + 8)), float(WZ // 2)]
    json.dump(cfg, open(sp2, 'w', encoding='utf-8'), indent=2)
    print('world.npy written:', Wu.shape, 'center surface y=%d camera=%r' % (top, cfg['camera']['pos']))

    # 顺手核对：场景里的方块表能不能被 BoundLopeGL 的加载器认出来
    TEXS, TEXA, S_FACE, emis, names = mc.BL.load_atlas(OUT)
    print('atlas check: TEXS', TEXS.shape, 'S_FACE', S_FACE.shape, 'emissive', emis, 'blocks', len(names))


if __name__ == '__main__':
    write_assets()
    build_world()