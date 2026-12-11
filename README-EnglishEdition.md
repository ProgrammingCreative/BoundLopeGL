BoundLopeGL
===========
A voxel ray tracer that lives entirely inside a compute shader.

The whole screen is one dispatch: one thread = one pixel = one ray. Per frame the CPU does three
things -- set a handful of uniforms, dispatch once, hand the result texture over. No vertex
buffers, no triangles, no rasterizer.

"Bound" is the bounding box, and also the bounce: a ray doesn't crawl cell by cell, it hops.


Features
--------
- Three-level hopping: 16^3 macro brick -> 4^3 block bitmask -> exact 1^3 cell stepping
- The 4^3 mask is packed into 64-bit words, the whole table is 192 KB and stays in L2; each
  workgroup preloads its local 4x4x4 window into shared memory
- Two optional conservative hops: an SDF distance field (chamfer 1/sqrt2/sqrt3, two-pass) and a
  4-cell / 16-cell distance-field pyramid
- Per pixel: face-normal lighting + separate sky/block light channels (0..15 each) +
  corner-interpolated AO + texture atlas sampling
- Alpha-blended faces accumulate front to back and terminate early once opacity reaches 0.95
- Output is one RGBA8 texture: RGB is color, A is hit distance / FARFOG, so fog depth comes free
- Up to 32 dynamic SDF boxes with orientation and a face texture, intersected by the same ray
- Scenes are data, not code: a scene folder (json + PNG) is enough, no Python edits
- Custom block sizes: a cell can belong to a larger block (integer multiple, aligned to that
  multiple) and the texture is stretched over the whole block face instead of repeating per cell


Layout
------
GPU_CS        the full compute shader (three-level hops, SDF/pyramid, AO, atlas, fog, blending,
              statistics counters)
_pack_m4      voxel array -> 4^3 block bitmask (bit = lx + 4*ly + 16*lz)
_sdf_sweep    chamfer 1/sqrt2/sqrt3, two sweeps, distance to the nearest solid cell
              (always underestimates, never overshoots)
_sdf_full     recompute the whole field
_sdf_patch    recompute a radius-16 window for one changed cell, write back radius 8;
              equivalent to a full rebuild
_pyr_down      downsample the field one level
_pyr_build     build the 4-cell and 16-cell levels
_pyr_tex       field -> R8UI textures (integer format only; R8_UNORM gets filtered and is ruined)
BoundLopeGL   the renderer class: sync world / render one frame / read pixels back / release

Data layer (scenes, below the engine; the engine itself never reads a file)

build_macro(W3D)                 voxel array -> 16^3 brick occupancy, so nobody computes it by hand
load_atlas(base, blocks=None)    blocks.json + PNG -> TEXS, TEXA, S_FACE, emissive ids, names
load_sizes(base, blocks=None)    blocks.json "size" fields -> {block id: edge length}
build_bsize(W3D, sizes=None)     {id: edge} -> one edge-length byte per cell (see Block sizes)
build_light(W3D, emissive=None)  sky light and block light, 0..15 each
load_world(spec, base=".")       .npy / PNG heightmap / procedural generator -> W3D
load_scene(path)                 scene folder -> bundle with arrays, camera, sun, flags
make_engine(ctx, bundle)         bundle -> a ready renderer (also forces C-contiguous arrays)
demo_scene()                     the same bundle, built with no files at all

Runner (what sits behind `python BoundLopeGL.py`)

main(argv=None)                  scene folder, window size, keyboard camera, one render per frame


Requirements
------------
- A GPU with OpenGL 4.3 or newer (compute shaders plus image load/store). Development machine is
  an Intel Arc 140T; AMD, NVIDIA and Intel all work.
- Python 3.10 or newer
- Packages: moderngl 5.x, numpy, numba, pillow, pygame-ce

pygame-ce is only for the window. The engine itself never draws to one -- it renders into a
texture -- but the bundled runner uses it, so a plain checkout needs it installed.


Running it
----------
This is a repository you clone and run, not a package you install and import. There is nothing on
PyPI, there is no importable BoundLopeGL module to depend on: the engine is one file, and running
that file opens a window.

    git clone <repository url> BoundLopeGL
    cd BoundLopeGL

    python -m venv .venv
    .venv\Scripts\activate            # Windows
    source .venv/bin/activate         # macOS / Linux

    pip install -r requirements.txt
    python BoundLopeGL.py scenes/demo

Controls, once the window is up:

    W A S D        move along the ground
    Space / Shift  up / down
    arrow keys     look around
    Esc            quit

The title bar carries the live frame rate. Startup is slower than the frame rate suggests: the
distance field is built on the CPU before the first frame -- seconds with numba, closer to a
minute without it. After that every frame is GPU work.

Any scene folder works, and the window size is optional:

    python BoundLopeGL.py scenes/demo_big
    python BoundLopeGL.py scenes/demo 1280 800

The engine always renders at 480x300 and the window only scales that up, so a larger window costs
nothing.


The same frame, without the data layer
--------------------------------------
The data layer exists so that scenes are data rather than code. If you are working on the engine
itself, skip it and hand the constructor arrays -- this is what the runner does inside:

    import moderngl
    from BoundLopeGL import BoundLopeGL

    ctx = moderngl.create_standalone_context(require=430)
    eng = BoundLopeGL(ctx, W3D, LIGHT, BLIGHT, MACRO, TEXS, TEXA, S_FACE)

    eng.render(cam=(64.0, 30.0, 64.0), yaw=0.0, pitch=1.2,
               OX=0, OZ=0, LD=(0.4, -0.8, 0.3),
               sheep=[], ao=True, skip=True, fl=330.0)

    rgb = eng.read()      # (480, 300, 3) uint8, row 0 is the bottom of the image
    dep = eng.dep         # (480, 300) float32, per-pixel hit distance

After the world changes, call eng.sync(W3D, LIGHT, BLIGHT, MACRO, BSIZE) once: masks and the
distance field are updated together (only windows around changed cells are rebuilt). The
constructor already syncs, so the very first render has a picture. Omit BSIZE and the block edges
stay as they were.


API
---
BoundLopeGL(ctx, W3D, LIGHT, BLIGHT, MACRO, TEXS, TEXA, S_FACE,
            sdf=True, pyr=False, skip16=True, stat=False, BSIZE=None)

    ctx      an existing moderngl context, created with require=430
    sdf      branch C, distance-field hop, on by default
    pyr      branch D, pyramid hop, off by default (depends on sdf)
    skip16   branch A, 16^3 brick hop, on by default
    stat     enable the statistics counters (one atomic add per pixel, very slow, profiling only)
    BSIZE    uint8 (128, 96, 128) edge length per cell, from build_bsize; None means "all 1"

sync(W3D, LIGHT, BLIGHT, MACRO, BSIZE=None)
    Call only when the world actually changed. Re-uploads the three voxel textures and rebuilds
    the 4^3 masks; the distance field is patched incrementally, or fully rebuilt if too much moved.
    Pass BSIZE whenever the block sizes changed too, otherwise the old edges stay in place.

render(cam, yaw, pitch, OX, OZ, LD, sheep, ao, skip, fl)
    cam      camera position in floating-point cell coordinates
    yaw      yaw in radians
    pitch    pitch in radians; positive looks down (fw.y = -sin(pitch))
    OX, OZ   world origin offset in cell coordinates, for a window that follows the player
    LD       directional light vector, unit length, pointing toward the light
    sheep    list of dynamic SDF boxes [(x, y, z, yaw), ...], at most 32; empty means none
    ao       ambient occlusion toggle
    skip     16^3 brick hop toggle
    fl       focal length in pixels, FL = (RW/2) / tan(FOV/2)

read()
    Reads one frame back and returns (480, 300, 3) uint8. Convention: the GL origin is
    bottom-left, so row 0 is the bottom row -- flip it yourself if needed.
    Distance is recovered as dep = alpha * 80 / 255.

release()
    Releases every GL object the engine owns. The context belongs to the caller.


Data formats
------------
Voxel arrays are numpy arrays in [x, y, z] order (they become texture3d objects that are sampled
as (z, y, x) internally).

    W3D      uint8  (128, 96, 128)   block id, 0 = air
    LIGHT    uint8  (128, 96, 128)   sky light, 0..15
    BLIGHT   uint8  (128, 96, 128)   block light, 0..15
    MACRO    int32  (8, 6, 8)        16^3 brick occupancy, 0 = empty, non-zero = something inside
    TEXS     uint8  (N, 16, 16, 3)   texture atlas, 16x16 pixels per tile
    TEXA     uint8  (N, 16, 16)      matching alpha
    S_FACE   uint8  (16, 16, 3)      one face texture; its center pixel colors the head of a
                                     dynamic box
    BSIZE    uint8  (128, 96, 128)   edge length of the block that cell belongs to, 1..32

Each block occupies three consecutive layers of the atlas: layer = id * 3 + face, with the order
the shader actually samples -- 0 = bottom, 1 = side, 2 = top. Up-facing surfaces sample layer 2
(tface == 2 in the shader), so putting the top texture on layer 0 shows the bottom texture on
every floor. TEXS needs at least (max block id + 1) * 3 layers.


Block sizes
-----------
A block can be bigger than one cell. Sizes live in blocks.json ("size": K, default 1) and are
resolved by build_bsize, which merges cells into K x K x K blocks under two rules:

    - a region is merged only if all K^3 cells hold the same block id;
    - block corners sit on multiples of K, so the shader derives the corner as i - i % K from
      the cell index and the edge alone. That is why no origin table is needed on the GPU.

Consequences worth knowing before you pick K:

    - K has to divide the world in that axis to be used all the way to the edge. Leftover
      strips stay at 1 instead of raising an error, so nothing is ever drawn wrong.
    - a size-K block needs K cells of the same material. A one-cell-thick surface layer can
      never be a 2x block, so a "grass on top, dirt below" terrain shows 1x grass and merged
      dirt. If you want visible big blocks, make the surface itself thick and give that id
      the size.
    - the geometry does not change: the same cells are solid either way. Only the texture
      scale changes -- one tile stretched over the whole block face instead of repeating per
      cell. Ambient occlusion, lighting and depth stay per cell, exactly as with size 1: a
      block-wide AO interpolation was tried and reverted, because a single occluded corner
      smeared over a quarter of the face and read as a black patch.


Scenes (data, not code)
-----------------------
A scene is a folder. None of it needs Python:

    scenes/demo/
      scene.json     world source, camera, sun, switches
      blocks.json    block table: id, name, textures, colour, light
      tex/*.png      textures, any size, resized to 16x16 with nearest-neighbour
      world.npy      optional: the world itself (a PNG heightmap or a generator also works)

scene.json:

    {"world":  {"gen": "hills", "base": 10, "amp": 5, "solid": 2, "surface": 3, "seed": 7},
     "camera": {"pos": [64, 26, 14], "yaw": 0.0, "pitch": 0.42},
     "sun":    {"dir": [0.4, -0.8, 0.3]},
     "render": {"fov": 72, "ao": true, "skip16": true, "sdf": true, "pyr": false}}

world takes one of three forms:

    {"source": "world.npy"}                            uint8 (128, 96, 128), indexed [x, y, z]
    {"source": "height.png", "maxh": 20, "surface": 3} greyscale height; row is z, column is x;
                                                       grey 0..255 maps to height 0..maxh, and the
                                                       topmost cell of each column becomes surface
    {"gen": "flat" | "hills" | "caves", ...}           flat: top; hills: base, amp, seed;
                                                       caves: hills with carved tunnels (threshold)

light is either {"source": "light.npy"} -- an (X, Y, Z, 2) array of sky and block light -- or
absent, in which case it is built for you: sky light 15 down any unobstructed column, then
sideways decay; block light spreads out from every block whose entry carries "light".

blocks.json:

    {"blocks": [
      {"id": 1, "name": "stone", "tex": "tex/stone.png"},
      {"id": 3, "name": "grass", "top": "tex/grass_top.png",
                                 "side": "tex/grass_side.png", "bottom": "tex/dirt.png"},
      {"id": 4, "name": "torch", "color": [255, 214, 120], "light": 14}]}

    tex                  a single texture for all three faces
    top / side / bottom  per-face textures; a missing one falls back to tex, then to color
    color                [r, g, b], used when no texture is given
    light                0..15 block-light emission
    size                 block edge length in cells, 1..32, default 1 (see Block sizes)

Missing files are not fatal: no texture means a palette colour, so the scene still renders.

Size has to match the shader consts. When it doesn't, load_world raises with the shape it got and
the exact two places to change (WX/WY/WZ here, const int RW,RH,WX,WY,WZ in the shader). There is
no silent cropping or padding.


Loader API
----------
    build_macro(W3D)                 -> MACRO, 16^3 occupancy; never build this by hand
    load_atlas(base, blocks=None)    -> TEXS, TEXA, S_FACE, emissive ids, name map
    load_sizes(base, blocks=None)    -> {block id: edge length}, only for ids with "size" > 1
    build_bsize(W3D, sizes=None)     -> BSIZE, per-cell edge length (no sizes means all 1)
    build_light(W3D, emissive=None)  -> LIGHT, BLIGHT
    load_world(spec, base=".")       -> W3D
    load_scene(path)                 -> bundle: arrays + camera + sun + render flags (fl included)
    make_engine(ctx, bundle)         -> a ready BoundLopeGL
    demo_scene()                     -> the same bundle, generated in memory, no files needed


Invariants (read this before touching the shader)
-------------------------------------------------
1. Every loop iteration must strictly advance. If a hop didn't cross a cell boundary it doesn't
   count as a hop -- fall back to per-cell stepping immediately. Otherwise the ray hops in place
   until it runs out of steps, which shows up as whole patches of missing geometry.
2. The per-axis next-boundary time t1 is always recomputed from the camera origin with the same
   formula, never accumulated. Floating-point drift turns into a visible seam at grazing angles.
3. Judge the cell immediately after a hop lands: invalidate the block mask, step no extra cell,
   and derive the entry face from the exit time minus one cell.
4. The SDF hop keeps a margin of sd - 1.5. sd measures cell-center to cell-center distance, while
   the ray can sit anywhere inside its cell, so it has to cover the cell radius, half a diagonal
   and the chamfer error.
5. Coarse pyramid levels store a lower bound; subtract the distance from the current point to the
   cell center before using them.
6. World size and resolution are shader consts. Change them on both sides; the constructor
   validates and fails loudly on a mismatch.


Performance
-----------
Development machine: Intel Arc 140T, 480x300 (115200 pixels, 3600 workgroups of 8x4).

    view                     frame rate
    looking down at ground   ~2600
    looking up at sky        ~1400
    horizon, distant hills   ~800 - 900
    slightly downward        ~1100

Frame rate swings with the view because the average ray length changes. Looking at nearby ground,
rays hit after a few cells; looking up, most rays travel all the way to the 80-cell fog limit and
give up. Rays that hit nothing are what this engine actually costs.

All three hop switches are pure optimizations and must produce identical output; turning any of
them off only changes speed:

    skip16   biggest win on sky and long empty paths, only a few percent in dense forest at eye
             level; it raises the floor
    sdf      a net loss on pure block worlds (about -5%); it is on by default only so the same
             intersection code can later handle arbitrary shapes
    pyr      saves a little on top of the field, also small, off by default

Jumps like SDF barely pay off in a pure voxel scene, because block geometry is hard and
grid-aligned. Their value is that the same intersection code can later eat arbitrary shapes
(non-voxel scenes, UI panels) -- the price is maintaining a distance field.


Limitations
-----------
- Axis-aligned integer blocks only: no CSG, no arbitrary geometry, no skeletal animation
- World size is fixed at 128x96x128 and resolution at 480x300, both as shader consts
- No frustum or tile culling; every pixel is recomputed every frame
- Blended faces rely on alpha accumulation, so only a limited number of layers stack up before
  the ray terminates at 0.95
- Hard shadows only (face orientation x light value x AO); no soft shadows


Roadmap
-------
- Smooth lighting: a smoothed version of sky light propagation to replace per-cell values
- RT: reflections and shadows beyond the primary hit, with soft shadows built on top
- TAA: temporal antialiasing
- All three ship as plug-ins with independent switches; the core stays free of conditionals


FAQ
---
Q: Task Manager shows 0% GPU "Compute" while everything sits in "3D". Is the compute shader even
   running?
A: Those counters come from Direct3D engine statistics. On most drivers the OpenGL compute queue
   isn't counted there and gets folded into 3D. To tell whether compute is really running, watch
   the frame rate or diff the image with the dispatch disabled -- don't trust that percentage.

Q: Is 2600 fps real?
A: That's the CPU-side frame loop. At 480x300 the cost of issuing a dispatch is already the same
   order as the GPU work, so the number mostly means "not GPU-bound". For real GPU time you have
   to insert a finish and force synchronization.


License
-------
GNU General Public License, version 3 (GPLv3).

You may use, study, modify and redistribute this engine, including commercially, provided that
whatever you distribute that contains it is also released under the GPL with its source
available. Shipping it inside something closed-source needs a separate commercial license from
the author.

Copyright (C) 2026 ProgrammingCreative
