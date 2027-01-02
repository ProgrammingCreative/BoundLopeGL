BoundLopeGL
===========
A pure-GPU voxel ray tracer: Windows/Linux use OpenGL 4.3 compute, macOS uses the OpenGL 4.1
fragment backend. v1.6.0 is the cross-platform release: all GLSL lives in external `shader/` files
and the runner supports extensions and hot reload.

On the compute path the whole screen is one dispatch: one thread = one pixel = one ray. On the
fragment path one fullscreen triangle produces one fragment = one pixel = one ray. There are no
vertex buffers (except the present fullscreen triangle) and no rasterized scene geometry.

"Bound" is the bounding box, and also the bounce: a ray doesn't crawl cell by cell, it hops.


![BoundLopeGL performance poster (Intel Arc 140T, compute backend): 51 FPS at 4K, 191 FPS at 1080p, pure-Python voxel ray tracing on an integrated GPU](docs/assets/performance-poster.png)

> The 3-second version: **2,168 FPS** at 480×300 · **191 FPS** at 1080p · **82.6 FPS** at 2880×1800 · **51.3 FPS** at 4K (Intel Arc 140T integrated GPU, fixed-camera measurement). The 20-second measured FPS GIF and reproduction command are in [Performance](#performance).


Features
--------
- Three-level hopping: 16^3 macro brick -> 4^3 block bitmask -> exact 1^3 cell stepping
- The 4^3 mask is packed into 64-bit words, the whole table is 192 KB and stays in L2; each
  workgroup preloads its local 4x4x4 window into shared memory
- Two optional conservative hops: an SDF distance field (chamfer 1/sqrt2/sqrt3, two-pass) and a
  4-cell / 16-cell distance-field pyramid
- Per pixel: face-normal lighting + separate sky/block light channels (0..15 each) +
  corner-interpolated AO + texture atlas sampling
- Per-block six-face textures: +X/-X/+Y/-Y/+Z/-Z can each use a different tile; legacy
  top/side/bottom/tex keys fall back automatically, so old scenes keep working
- Block textures live in a 2D atlas (a square grid of 16x16 tiles, power-of-two columns): no
  texture array, so the Intel 2048-layer limit no longer applies; 130 block IDs need only a
  1024x1024 atlas, sampled exactly with integer texelFetch
- Block ID limit raised to 2048 (0 = air): W3D is now uint16 and the GPU texture is R16UI;
  block ID 2048 needs 61470 mip tiles, a 256-column 4096x4096 (64 MB) 2D atlas; IDs above 2048
  fail with a clear error
- Alpha-blended faces accumulate front to back and terminate early once opacity reaches 0.95
- Output is one RGBA8 texture: RGB is color, A is hit distance / view distance, so fog depth comes free
- Up to 32 dynamic SDF boxes with orientation and a face texture, intersected by the same ray
- Scenes are data, not code: a scene folder (json + PNG) is enough, no Python edits
- Custom block sizes: any float, per axis if you want. The block's box is intersected directly,
  so 1.5 really is 1.5 wide (integer sizes tile exactly, non-integer ones leave gaps)
- Arbitrary voxel shapes: drop a MagicaVoxel .vox in as an instance. Fitting it into one cell
  gives you "a block of any shape", spanning several cells gives you "an object of any shape",
  and both run through the same code; orientation is limited to multiples of 90 degrees. When a
  world has no instances that branch is not even compiled into the shader, so plain terrain costs
  nothing
- Dynamic voxels: a model can move every frame. The look lives in a resource pack
  (resource_pack/appearance.json), the action in a behavior pack
  (behavior_pack/behavior.json), and positions are floats. They occupy no cells and never enter the
  distance field, so moving rebuilds nothing -- one frame rewrites a 1.5 KB instance table
- Custom world size and view distance: each world axis is 1..1024 (from the `.npy` shape, or `world.size`
  for generators/height maps), and view distance is 1..1024 (default 80, set via `render.view_dist`
  or `--view-dist` on the command line). Legacy 128x96x128, view-distance-80 scenes are unchanged
- v1.6.0 cross-platform: the runner no longer embeds GLSL; shaders are loaded from `shader/` per
  platform. Windows/Linux keep the GL 4.3 compute backend; macOS gets a GL 4.1 fragment backend
  (first release: static-world core only; static instances and dynamic instances raise a clear error)
- Extension system: `extensions/*.py` are auto-discovered; write `def register(api): ...` to get
  `on_frame`/`on_key`/`on_unload`/`command`/`state`/`capabilities`, with module hot reload,
  persistent state and failed-reload rollback
- Shader hot reload: edit the platform file in `shader/`, press `F6`, or start with `--watch`;
  a failed compile keeps the previous program alive
- Developer hotkeys: `F5` reload everything, `F6` shaders only, `F7` extensions only


Layout
------
In the repository

shader/boundlope-compute-Windows-Linux.glsl          Windows/Linux trace shader (GL 4.3 compute)
shader/boundlope-present-vert-Windows-Linux.glsl     Windows/Linux present vertex
shader/boundlope-present-frag-Windows-Linux.glsl     Windows/Linux present fragment
shader/boundlope-fragment-macOS.glsl                 macOS trace shader (GL 4.1 fragment)
shader/boundlope-present-vert-macOS.glsl             macOS present / fullscreen vertex
shader/boundlope-present-frag-macOS.glsl             macOS present fragment
tools/build_release.py                               builds three platform releases + dist zips + SHA-256
tools/check_shaders.py                               compile-checks all platform shaders (GL 4.1 + 4.3)
tools/macOS-smoke.py                                 macOS smoke test: report + screenshot
tools/bench.py                                       reproducible GPU benchmark (--backend/--shader-dir)
extensions/hello.py                                  example extension (auto load, reload, state)
docs/CROSS_PLATFORM.md                               cross-platform architecture, backends, build, verify
docs/EXTENSIONS.md                                   extension API, hot reload, capability checks

Inside the engine file (run the platform .py with shader/ next to it; no embedded GLSL anymore)

_pack_m4      voxel array -> 4^3 block bitmask (bit = lx + 4*ly + 16*lz)
_m4_tex_bytes mask array -> RG32UI 2D texture bytes (fragment backend; GL 4.1 has no SSBO)
_atlas_dims   block-texture 2D atlas sizing (power-of-two columns, errors past the 2D limit)
_pack_atlas2d mip tile array -> 2D atlas (tile index to row/column mapping, unused slots stay 0)
_sdf_sweep    chamfer 1/sqrt2/sqrt3, two sweeps, distance to the nearest solid cell
_sdf_full     recompute the whole field
_sdf_patch    recompute a radius-16 window for one changed cell, write back radius 8
_pyr_down     downsample the field one level
_pyr_build    build the 4-cell and 16-cell levels
_pyr_tex      field -> R8UI textures (integer format only)
_build_src    loads the platform shader file, injects size/view-dist constants, strips INS/DYN/MOD
BoundLopeGL   renderer class: sync world / render one frame / read pixels / release /
              reload_shaders / spawn, dyn_tick, dyn_set, dyn_clear (compute backend)
_Blit         present fullscreen-triangle wrapper using external shaders (reload/draw/release)
ExtensionAPI / ExtensionManager  extension API and auto-discovery / hot-reload manager

Data layer (scenes, below the engine; the engine itself only reads shader/ at runtime)

build_macro(W3D)                 voxel array -> 16^3 brick occupancy
load_atlas(base, blocks=None)    blocks.json + PNG -> TEXS, TEXA, S_FACE, emissive ids, names
load_sizes(base, blocks=None)    blocks.json "size" fields -> {block id: (sx, sy, sz)}
build_blocks(W3D, sizes=None)    sizes -> (BID, BTAB): per-cell block owner + shader box table
load_vox(path)                   MagicaVoxel .vox -> voxel indices (1..255) + 256-color palette
build_instances(W3D, models, insts, base)
                                 scene.json "models"/"instances" -> IID, MINS, MODELS, PAL
load_appearance(path)            resource pack -> looks: model, k, tint, palette overrides, rots
load_behavior(path, looks)       behavior pack -> entities; unknown look raises here
build_light(W3D, emissive=None)  sky light and block light, 0..15 each
load_world(spec, base=".")       .npy / PNG heightmap / generator -> W3D
load_scene(path)                 scene folder -> bundle with arrays, camera, sun, flags
make_engine(ctx, bundle, ..., backend=None, shader_dir=None)
                                 bundle -> a ready renderer (optional backend / shader folder)
demo_scene()                     the same bundle, built with no files at all

Runner (behind running the platform release .py)

main(argv=None)                  scene folder, window size, CLI flags, keyboard camera, extensions/reload
_gl_blit(ctx, shader_dir=None, backend=None)  returns a _Blit object (compatibility entry point)


Requirements
------------
- Windows / Linux: a GPU with OpenGL 4.3 or newer (compute shaders plus image load/store), using
  the GL 4.3 compute backend. Development machine is an Intel Arc 140T; AMD, NVIDIA and Intel work
- macOS: OpenGL 4.1 Core (the highest macOS offers), using the GL 4.1 fragment backend. The first
  release supports the static-world core only; static instances, dynamic instances/voxels and
  `--stat` are rejected or disabled with a clear message
- Python 3.10 or newer
- Packages: moderngl 5.x, numpy, numba, pillow, pygame-ce

pygame-ce opens the window and collects input. The window itself is a GL core context (4.3 for the
compute backend, 4.1 for the fragment backend), so the engine computes and presents inside it and no
pixels go through the CPU. If the GPU or driver cannot provide the required core context, the runner
falls back to the old path (read the frame back, let pygame scale and blit it): same image, much
lower frame rate, and it prints a one-line notice.


Setting up
----------
There is nothing to install as a package and nothing to import: this is a program you download
and run. Two ways to get it, and you install dependencies yourself either way.

Full repository (code + shader source + docs + requirements + scenes):

    git clone <repository url> BoundLopeGL
    cd BoundLopeGL
    pip install -r requirements.txt

Platform release package (the `BoundLopeGL-v1.6.0-<Platform>.zip` in Releases):

    Unpack it and keep the folder intact (engine + shader/ + extensions/ + scenes/ are included):
    pip install -r requirements.txt

Since v1.6.0 the release is no longer a bare single `.py`; **the platform program must sit next to
`shader/`**. Historical files such as `BoundLopeGL-release-v1.5.2.py` remain untouched.

A virtual environment is optional but keeps your global Python clean:

    python -m venv .venv
    .venv\Scripts\activate            # Windows
    source .venv/bin/activate         # macOS / Linux


Running it
----------
Run the release file for your platform (`-Windows`, `-Linux` or `-macOS`):

    python BoundLopeGL-v1.6.0-Windows.py scenes/demo    # Windows
    python BoundLopeGL-v1.6.0-Linux.py scenes/demo      # Linux
    python BoundLopeGL-v1.6.0-macOS.py scenes/demo      # macOS

**`shader/` must stay next to the program, and `scenes/` is required.** The platform zips include
everything; running from the repository root also works because the root has the full `shader/`
and `extensions/` folders:

    BoundLopeGL-v1.6.0-Windows.py
    shader/           platform GLSL files (missing files raise a clear error)
    extensions/       hello.py and your extensions
    scenes/
      demo/           scene.json, blocks.json, tex/*.png
      demo_big/       same, with 4-cell blocks

Controls, once the window is up:

    W A S D        move along the ground
    Space / Shift  up / down
    mouse          look around (the cursor is grabbed by the window, nothing to hold)
    F5             reload everything (shaders + extensions)
    F6             reload shaders only
    F7             reload extensions only
    Esc / Q        quit

The title bar carries the live frame rate. Startup is slower than the frame rate suggests: the
distance field is built on the CPU before the first frame -- seconds with numba, closer to a
minute without it. After that every frame is GPU work.

Any scene folder works, and the window size is optional. CLI flags also include `--res`,
`--view-dist`, `--backend`, `--shader-dir`, `--extensions`, `--extension`, `--no-extensions` and
`--watch`:

    python BoundLopeGL-v1.6.0-Windows.py scenes/demo_big
    python BoundLopeGL-v1.6.0-Windows.py scenes/demo 1280 800
    python BoundLopeGL-v1.6.0-Windows.py scenes/demo 1280 800 --res 960 600
    python BoundLopeGL-v1.6.0-Windows.py scenes/demo 1280 800 --view-dist 160
    python BoundLopeGL-v1.6.0-Windows.py scenes/demo --watch
    python BoundLopeGL-v1.6.0-Windows.py scenes/demo --backend fragment   # test fragment backend on Windows
    python BoundLopeGL-v1.6.0-macOS.py scenes/demo --shader-dir shader

By default the engine renders at 480x300 and the window only scales that up. To change the render
resolution pass `--res W H`. The compute backend requires W divisible by 8 and H by 4 (e.g.
`--res 960 600`); the fragment backend accepts any positive W/H. The focal length is recomputed from
the horizontal FOV for the new width, so framing stays the same. The upscale happens on the GPU: the
window is the GL context and the finished texture is drawn by the external present pass's fullscreen
triangle with nearest-neighbour sampling, so no pixel goes through the CPU. A larger window therefore
costs almost nothing, and the fps in the title bar is a real frame rate. View distance defaults to 80
cells and can be changed with `--view-dist N` (1..1024) or `render.view_dist` in the scene; it only
affects fog, clipping and empty-ray steps, never legacy scenes that keep the default 80.


Editing the shader
------------------
Shaders are no longer embedded in the engine. They live in `shader/`, split by platform and role:

    Windows / Linux (GL 4.3 compute)
      shader/boundlope-compute-Windows-Linux.glsl
      shader/boundlope-present-vert-Windows-Linux.glsl
      shader/boundlope-present-frag-Windows-Linux.glsl
    macOS (GL 4.1 fragment)
      shader/boundlope-fragment-macOS.glsl
      shader/boundlope-present-vert-macOS.glsl
      shader/boundlope-present-frag-macOS.glsl

Editing rendering is two steps: edit the platform file, then press `F6` (or start with `--watch`):

    # 1. edit shader/boundlope-compute-Windows-Linux.glsl (or the macOS one)
    python BoundLopeGL-v1.6.0-Windows.py scenes/demo --watch

Hot reload re-reads and compiles the shaders for the active backend; **if compilation fails the old
program stays active** and the error and traceback are printed. `F5` reloads shaders + extensions,
`F7` reloads extensions only. You can also call `eng.reload_shaders()` / `blit.reload()` directly.

`tools/embed_shader.py` is no longer needed. The old `shader/boundlope.glsl` and
`tools/embed_shader.py` are deprecated and will be removed after v1.6.0 is complete (they remain as
historical files for now and are never read at run time). Compile-check everything with:

    python tools/check_shaders.py

The `//@INS_BEGIN@`, `//@DYN_BEGIN@` and `//@MOD_BEGIN@` marker pairs are still used for compile-time
stripping -- leave them alone. In .glsl they are ordinary comments. On the fragment backend the
first release strips down to the static-world core; static/dynamic instance branches are removed and
the engine rejects those inputs with a clear error.

Drop extensions into `extensions/*.py` with `def register(api): ...`; see `docs/EXTENSIONS.md`.
See `docs/CROSS_PLATFORM.md` for backend differences, release builds and macOS verification.


Using the engine from your own script
-------------------------------------
The file is a program, not a tidy module, so import it by path under whatever name you like --
that works even when the file name contains dashes:

    import importlib.util, moderngl, sys
    spec = importlib.util.spec_from_file_location("blg", "BoundLopeGL-v1.6.0-Windows.py")
    blg = importlib.util.module_from_spec(spec); sys.modules["blg"] = blg; spec.loader.exec_module(blg)

    ctx = moderngl.create_standalone_context(require=430)     # compute backend
    eng = blg.BoundLopeGL(ctx, W3D, LIGHT, BLIGHT, MACRO, TEXS, TEXA, S_FACE)
    # Or the macOS fragment backend:
    # ctx = moderngl.create_standalone_context(require=410)
    # eng = blg.make_engine(ctx, scene_bundle, backend="fragment")

    eng.render(cam=(64.0, 30.0, 64.0), yaw=0.0, pitch=1.2,
               OX=0, OZ=0, LD=(0.4, -0.8, 0.3),
               sheep=[], ao=True, skip=True, fl=330.0)

    rgb = eng.read()      # (480, 300, 3) uint8, row 0 is the bottom of the image
    dep = eng.dep         # (480, 300) float32, per-pixel hit distance

After the world changes, call eng.sync(W3D, LIGHT, BLIGHT, MACRO, BID, BTAB) once: masks and the
distance field are updated together (only windows around changed cells are rebuilt). The
constructor already syncs, so the very first render has a picture. Omit BID and BTAB and the
block boxes stay as they were.


API
---
BoundLopeGL(ctx, W3D, LIGHT, BLIGHT, MACRO, TEXS, TEXA, S_FACE,
            sdf=True, pyr=False, skip16=True, stat=False, BID=None, BTAB=None,
            IID=None, MINS=None, MODELS=None, PAL=None, DYNV=None, ENT=None,
            rw=None, rh=None, wg=None, mip=True, view_dist=FARFOG,
            shader_dir=None, backend=None)

    ctx       compute backend: require=430; fragment backend: require=410
    shader_dir shader/ folder; None resolves program-dir shader/ -> cwd shader/ (also BOUNDLOPE_SHADER_DIR)
    backend    'compute' / 'fragment' / None (auto: macOS=fragment, otherwise compute)
    sdf      branch C, distance-field hop, on by default
    pyr      branch D, pyramid hop, off by default (depends on sdf)
    skip16   branch A, 16^3 brick hop, on by default
    stat     enable the statistics counters (one atomic add per pixel, very slow, profiling only)
    BID      uint16 (X, Y, Z) block index per cell, from build_blocks; None means "all plain"
    BTAB     float32 block table from build_blocks, two texels per block (origin, edge lengths)
    IID      uint16 (X, Y, Z) instance index per cell, 0 = no instance, from build_instances
    MINS     float32 instance table, four texels per instance (bbox origin, cells spanned,
             model z offset / palette row / voxels per cell)
    MODELS   uint8 (D, H, W) every model's voxels stacked along z, value = palette index, 0 = empty
    PAL      uint8 (rows, 256, 4) one palette row per model
    DYNV     {look: {orientation: (z offset, palette row, k, sx, sy, sz)}} from build_instances,
             every dynamic look already baked for each orientation it declared
    ENT      entities from the behavior pack (load_behavior); never required by the constructor,
             they are just what main() feeds to spawn
    rw, rh   internal render resolution, default 480x300 (compute: W divisible by 8, H by 4;
             fragment: any positive integers)
    wg       number of persistent workgroups, default 256; a fixed pool loops over 8x4 tiles
    mip      texture mip-pyramid switch, default True; toggle at run time with `eng.mip = 0/1`,
             0 disables mip-mapping (sampling falls back to the pre-mip path)
    view_dist view distance in cells, 1..1024, default 80; fog start/slope, step cap and depth decoding
             all follow it. `render.view_dist` in the scene is read by make_engine. At the default 80
             the exact legacy constants are kept, so output and performance are unchanged

    The instance branch is only compiled when IID is passed. With no instances at all the
    shader is built without that code and runs exactly like the version that never had the
    feature (measured: -0.4%, i.e. noise). The reverse is a mistake and raises: an engine built
    with no instances cannot later be given some via sync, because the code is not in the shader.

    The dynamic branch follows the same rule with DYNV: pass it and the per-pixel instance scan is
    compiled in; leave it out and the code is stripped, pixel-identical and no slower than a
    version that never had dynamic voxels (measured 0 difference over nine views).

spawn(name, pos=None, rot=None, motion=None, spin=None) -> index
    Creates one dynamic instance and returns its handle (an index into s.ents). name is an entity
    from the behavior pack or, failing that, a look name directly. pos is a float cell position
    (the bbox origin). rot is either one number (angle around the vertical axis, degrees) or
    [yaw, pitch, roll] Euler angles in degrees: yaw on a multiple of 90 with pitch and roll at 0
    uses the prebaked voxels, any other angle uses free rotation. motion overrides the behavior
    pack's motion for this instance only. Raises past 32 instances.

dyn_tick(dt)
    Advances every instance by dt seconds according to its motion. Pure CPU: a few dozen floats.

dyn_set(index, pos=None, rot=None)
    Places one instance by hand, bypassing the behavior pack (this is the hook for your own AI).
    rot works like spawn's: one number (vertical axis) or [yaw, pitch, roll], all in degrees.

dyn_clear()
    Drops every dynamic instance.

sync(W3D, LIGHT, BLIGHT, MACRO, BID=None, BTAB=None, IID=None)
    Call only when the world actually changed. Re-uploads the three voxel textures and rebuilds
    the 4^3 masks; the distance field is patched incrementally, or fully rebuilt if too much moved.
    Pass BID and BTAB whenever the block sizes changed too, otherwise the old boxes stay in place.
    Pass IID to swap the whole instance set (only on an engine that had instances from the start).

render(cam, yaw, pitch, OX, OZ, LD, sheep, ao, skip, fl, dyn=None)
    cam      camera position in floating-point cell coordinates
    yaw      yaw in radians
    pitch    pitch in radians; positive looks down (fw.y = -sin(pitch))
    OX, OZ   world origin offset in cell coordinates, for a window that follows the player
    LD       directional light vector, unit length, pointing toward the light
    sheep    list of dynamic SDF boxes [(x, y, z, yaw), ...], at most 32; empty means none
    ao       ambient occlusion toggle
    skip     16^3 brick hop toggle
    fl       focal length in pixels, FL = (RW/2) / tan(FOV/2)
    dyn      None draws the instances driven by the behavior pack; a list overrides them for this
             frame only: [("look", x, y, z, rot), ...] or [{"look": ..., "pos": ..., "rot": ...}]

read()
    Reads one frame back and returns (480, 300, 3) uint8. Convention: the GL origin is
    bottom-left, so row 0 is the bottom row -- flip it yourself if needed.
    Distance is recovered as dep = alpha * view_dist / 255 (with the default 80 this is the legacy
    constant 80/255).

release()
    Releases every GL object the engine owns. The context belongs to the caller.


Data formats
------------
Voxel arrays are numpy arrays in [x, y, z] order (they become texture3d objects that are sampled
as (z, y, x) internally).

    W3D      uint16 (X, Y, Z)        block id, 0 = air, range 0..2048; X/Y/Z are 1..1024, default (128, 96, 128)
    LIGHT    uint8  (X, Y, Z)        sky light, 0..15
    BLIGHT   uint8  (X, Y, Z)        block light, 0..15
    MACRO    int32  (GX, GY, GZ)     16^3 brick occupancy, 0 = empty, non-zero = something inside;
                                     each dimension is ceil(X/16), ceil(Y/16), ceil(Z/16), built by build_macro
    TEXS     uint8  (N, 16, 16, 3)   texture atlas (6 layers per block), 16x16 pixels per tile
    TEXA     uint8  (N, 16, 16)      matching alpha
    S_FACE   uint8  (16, 16, 3)      one face texture; its center pixel colors the head of a
                                     dynamic box
    BID      uint16 (X, Y, Z)        which custom block owns that cell, 0 = plain cell
    BTAB     float32 (H, W, 4)       block table: two texels per block, origin then edge lengths
    IID      uint16 (X, Y, Z)        which model instance owns that cell, 0 = none
    MINS     float32 (H, W, 4)       instance table: four texels per instance -- bbox origin,
                                     (cells spanned), (z offset in MODELS, palette row, k)
    MODELS   uint8  (D, H, W)        every model's voxels stacked along z, value = palette index
    PAL      uint8  (rows, 256, 4)   palette, one row of 256 RGBA per model

Each block occupies six consecutive layers of the atlas: layer = id * 6 + face, in the order
the shader actually samples -- 0 = +X, 1 = -X, 2 = +Y (top), 3 = -Y (bottom), 4 = +Z, 5 = -Z.
Every face can use its own texture. TEXS / TEXA need at least (max block id + 1) * 6 layers
(air, id 0, also takes six transparent layers). Callers that pass TEXS / TEXA to the engine by
hand must use this six-layer layout; load_scene reads blocks.json and handles the legacy keys.


Block sizes
-----------
A block can be a different size than one cell, and any float is allowed. Sizes live in
blocks.json ("size": 1.5, or "size": [2, 1.5, 3] for per-axis values, default 1) and are
resolved by build_blocks, which produces two things:

    BID    one uint16 per cell: which block that cell belongs to, 0 = a plain cell
    BTAB   a float table, two texels per block: origin xyz, then the three edge lengths

The shader reads the id, fetches the box, intersects the box, and that is the surface. So a
1.5 block really is 1.5 wide, and its face can sit in the middle of a cell.

How a block gets its cells:

    - the cell footprint is ceil(size) per axis, so 1.5 needs 2 cells and 4 needs 4
    - a region is merged only if every cell of it holds the same block id, and block corners
      sit on multiples of the footprint (bigger blocks claim first, smaller ones fit around)
    - cells that cannot be merged stay plain (id 0) instead of raising an error

What you actually see, and this is the difference from an integer-only scheme:

    - integer sizes (2, 4, 8) tile exactly: no gaps, and the surface sits exactly where it did,
      so a 2x world is geometrically identical to a 1x world. What changes is the texture scale --
      one tile stretched over the whole block face instead of repeating per cell (measured on a
      flat world: 96% of pixels differ, by at most 15/255, purely from the stretch).
    - a non-integer size leaves real gaps of ceil(size) - size. 1.5 gives a 0.5 gap on two
      sides of every block; on flat ground that reads as thin seams, on a cliff as slots.
    - with gaps, a solid world is no longer sealed: a 1.5 lattice has 0.5-wide shafts running
      straight down through it, and rays go through them to the sky. Measured on a fully solid
      flat world: 0 sky pixels at size 1 and 2, about 3% of the frame at size 1.5. That is
      correct behaviour for cubes with gaps, not a bug -- if you need a sealed world, use an
      integer size.
    - sizes below 1 are drawn as small cubes with gaps all around them, which in a sealed
      world means looking through the floor. The world grid is one cell, so a block cannot be
      denser than the grid it is built from.
    - AO, lighting and depth stay per cell: a block-wide AO interpolation was tried and
      reverted, because one occluded corner smeared over a quarter of the face and read as a
      black patch.
    - a block is shaded once even when it spans several cells, so a translucent block no
      longer stacks its own faces.

Cost when you do not use it: BID is all zeros, every cell takes the plain path, and the only
price is one extra texture read plus a comparison per hit. Measured at 480x300 on an Intel
Arc 140T: 1.277 ms/frame without sizes, 1.286 ms with the check in place, and 1.304 ms with
a size-4 world (all inside run-to-run noise).


Voxel models (.vox instances)
-----------------------------
Blocks stay blocks, but you can also drop a MagicaVoxel .vox in as an "instance": one instance is
a little cloud of voxels sitting in some cells, and the shape is up to you. The same mechanism
covers both readings:

    k = model edge length     the model exactly fills one cell -> a block of any shape
                              (a 16^3 model with k=16)
    k < model edge length     the model spans several cells    -> an object of any shape
                              (a 16^3 model with k=8 occupies 2x2x2 cells)

Intersection takes two steps: the ray first does a slab test against the instance's bounding box
(the same routine the block boxes use), and once inside it walks the model's voxels with the same
DDA. The core is still three-level hopping plus exact per-cell stepping -- there is no second
shape system.

Orientation is limited to multiples of 90 degrees (0/90/180/270). The rotation does not happen in
the shader: np.rot90 bakes it into the voxel data in Python, so the shader contains no rotation
code at all and rotation costs nothing extra.

In a scene:

    "models": {"ball": "models/ball.vox", "ramp": "models/ramp.vox"},
    "instances": [
      {"model": "ball", "pos": [59, 13, 64], "k": 16, "rot": 0},
      {"model": "ball", "pos": [65, 13, 68], "k": 8,  "rot": 0},
      {"model": "ramp", "pos": [67, 13, 64], "k": 16, "rot": 90}]

    model    a name from models
    pos      bbox origin, integer cell coordinates (instances sit on whole cells only)
    k        how many voxels per cell: voxel edge = 1/k cell. k equal to the model's edge length
             means "one arbitrary shape in one cell"
    rot      multiples of 90 degrees around y; anything else raises

Rules and limits (all checked at load time, nothing deferred to render time):

    - an instance's cells must not contain terrain, and instances must not overlap. A cell belongs
      either to terrain or to one instance, and a clash raises ValueError -- far cheaper than
      comparing minimum t per pixel, and far easier to debug
    - cells spanned = ceil(model edge / k), and it must be a whole number of cells
    - model voxels are solid or empty, the value is a palette index; color comes from the .vox
      RGBA chunk and transparency follows the palette alpha
    - every model is stacked along z in one 3D texture, total depth capped at 1024 (the 3D texture
      depth limit); going over raises
    - only the first XYZI chunk of a .vox is read: split a multi-model MagicaVoxel file
    - models occlude light and feed the distance field and the 16^3 bricks too. Sky light under a
      model is identical to the same cell holding a block -- measured on a 1x1x1 solid model vs a
      plain block in that cell: 0 pixel difference, 0 depth difference

Cost (480x300, Intel Arc 140T, pure GPU time with a finish, same camera):

    no instances in the world                     same as the version without the feature
                                                  (-0.4%, i.e. noise)
    a screen-filling wall of models vs the same
    wall built from blocks                        +20% time, frame rate x0.83
    a handful of distant instances                not measurable

The worst case is a whole screen of model geometry: one extra bbox slab test plus a short local
DDA per pixel. Filling the view still only costs 17%, because bbox intersection is constant time
and usually cheaper than stepping cell by cell.


Dynamic voxels (behavior pack + resource pack)
----------------------------------------------
A static instance is part of the world: it occupies cells, feeds the distance field, occludes
light and gets AO. A dynamic instance is the opposite -- it is computed per frame and touches none
of the precomputed tables, so it can move (or teleport) for free and its position may be
fractional.

One dynamic instance = a look + an action, kept apart, the same split Minecraft makes between a
resource pack and a behavior pack:

    scenes/your_scene/
      resource_pack/
        appearance.json     the look: which model, how many voxels per cell, what color
        models/ball.vox
      behavior_pack/
        behavior.json       the action: where it starts, which way it faces, how it moves

appearance.json:

    {"looks": {
      "ball": {"model": "models/ball.vox", "k": 8,  "tint": [255, 200, 80]},
      "box":  {"model": "models/box.vox",  "k": 16, "palette": {"1": [90, 140, 220, 255]}},
      "ramp": {"model": "models/ramp.vox", "k": 8,  "rots": [0, 90]}}}

    model     relative to the directory holding appearance.json (the pack brings its own models);
              a key from models in scene.json works too
    k         voxels per cell, same meaning as for static instances; omitted means the model's
              longest edge, i.e. exactly one cell
    tint      [r, g, b] multiplied over the whole model; accepts both 0..255 and 0..1
    palette   {"palette index": [r, g, b, a]} recolors individual entries -- reskinning
    rots      which orientations to bake for this look (multiples of 90 only); all four by
              default. Free rotation at any angle (including pitch/roll) uses the 0-degree voxels
              plus a per-frame rotation matrix, so 0 must stay in rots (it does by default);
              [0] alone saves three bakes

One look takes one palette row: several colorways of the same .vox cost one upload of the voxels.

behavior.json:

    {"entities": {
      "ball_1": {"look": "ball", "spawn": [64, 20, 64],
                 "motion": {"type": "bob", "amp": 1.5, "speed": 0.4}},
      "guard":  {"look": "box",  "spawn": [60, 15, 50], "facing": 90, "spin": 45}}}

    look      must exist in the resource pack; a mismatch raises at load time, not at render time
    spawn     initial position in floating-point cell coordinates -- the bbox origin
    facing    initial orientation: one number (angle around the vertical axis, degrees) or
              [yaw, pitch, roll] Euler angles in degrees
    motion    one of the built-in motions below
    spin      angular velocity in degrees per second: one number spins continuously around the
              vertical axis, [wy, wp, wr] sets the rate for each axis; continuous angle, no 90-
              degree stepping

There are exactly four motions:

    {"type": "static"}                              stands still, spin still applies
    {"type": "bob", "amp": 1.5, "speed": 0.4}       bobs up and down; amp in cells, speed in Hz,
                                                    phase in radians
    {"type": "orbit", "center": [64, 18, 64],       circles center; radius in cells, speed in
     "radius": 6, "speed": 60, "dy": 2.0}           degrees per second, dy is an optional lift,
                                                    phase in degrees

Anything more elaborate is yours to write: the engine only moves the position and orientation into
the instance table.

Three levels of use, from hands-off to full control:

    b = load_scene("scenes/your_scene"); eng = make_engine(ctx, b)
    for e in b["ENT"]: eng.spawn(e["name"])      # entities declared by the behavior pack

    # level 1: fully automatic, driven by the behavior pack
    eng.spawn("ball_1")                            # a look name works too, skipping the pack
    eng.dyn_tick(dt); eng.render(...)              # one tick per frame; render picks them up

    # level 2: you compute the position (AI, physics, pathfinding)
    i = eng.spawn("guard")
    eng.dyn_set(i, pos=[60.5, 16.0, 50.25], rot=180)

    # level 3: no state at all, this frame listens to you
    eng.render(..., dyn=[("ball", 64.0, 20.5, 64.0, 0), ("box", 60, 15, 50, 90)])

Rules, all checked at load or call time:

    - at most 32 of them; one more raises (the table is 1.5 KB per frame)
    - a dynamic instance is entirely opaque; no blending inside the model -- transparency would
      make it hit itself over and over
    - it does take light and fog: sky light and block light of the cell it is hit in are applied,
      so it darkens in a cave and fades into fog with distance
    - it does not occlude light, cast a shadow, or enter the distance field or the 16^3 bricks,
      because those tables are built once at startup
    - no AO either: corner AO is precomputed into the atlas, and a dynamic instance has no such
      data, so its edges look slightly flatter than a block of the same shape
    - a wrong name, or a look that did not bake that orientation, is simply skipped: one instance
      missing instead of a broken frame
    - dynamic orientation is unrestricted: yaw on a multiple of 90 with pitch/roll at 0 uses the
      Python-prebaked voxels; every other angle uses free rotation (the world AABB comes from
      |M| * half-extent, the ray is transformed around the model centre into model space and runs
      the same local DDA, with one 3x3 matrix uploaded per instance per frame). Static instances
      are still limited to multiples of 90 degrees

Cost (480x300, Intel Arc 140T, paired alternating measurement, pure GPU time with a finish):

    1 instance     +2.6%
    3 instances    +6.6%
    32 instances   +19% (frame rate x0.84)

Each instance adds one bbox slab test plus a local DDA capped at 96 steps, and only for the pixels
it actually covers. With no dynamic instances the branch is not compiled into the shader at all
(pixel-identical to the version without the feature, measured 0 difference).
Free rotation (45 degrees) costs the same as a prebaked 0-degree instance: paired alternating
measurements give a 45/0 time ratio of about 1.0 (within +-3% for 1, 3 and 32 instances), and
with no dynamic instances the shader compiled for this version is byte-for-byte identical to the
previous one.


Scenes (data, not code)
-----------------------
A scene is a folder. None of it needs Python:

    scenes/demo/
      scene.json     world source, camera, sun, switches
      blocks.json    block table: id, name, per-face textures, colour, light
      tex/*.png      textures, any size, resized to 16x16 with nearest-neighbour
      world.npy      optional: the world itself (a PNG heightmap or a generator also works)
      resource_pack/ optional: looks for dynamic voxels (appearance.json + models/*.vox)
      behavior_pack/ optional: actions for dynamic voxels (behavior.json)

scene.json:

    {"world":  {"gen": "hills", "base": 10, "amp": 5, "solid": 2, "surface": 3, "seed": 7},
     "camera": {"pos": [64, 26, 14], "yaw": 0.0, "pitch": 0.42},
     "sun":    {"dir": [0.4, -0.8, 0.3]},
     "render": {"fov": 72, "ao": true, "skip16": true, "sdf": true, "pyr": false, "mip": true, "view_dist": 80},
     "models": {"ball": "models/ball.vox"},
     "instances": [{"model": "ball", "pos": [64, 13, 64], "k": 16, "rot": 0}],
     "packs": {"appearance": "resource_pack/appearance.json",
               "behavior":   "behavior_pack/behavior.json"}}

Render flags: fov is the field of view; ao toggles ambient occlusion; skip16 / sdf / pyr are the
three hop optimizations; mip toggles the texture mip pyramid (default true; false disables
mip-mapping -- see Texture mip-mapping); view_dist is the view distance (1..1024, default 80) and
can also be overridden with `--view-dist N` on the command line or the `view_dist=` constructor
argument. It is not a per-frame setting: rebuild the engine to change it.

models and instances are optional: leave them out and you get a plain block world, with the
instance branch not even compiled into the shader (see Voxel models).

packs is optional too: without it the loader looks for resource_pack/appearance.json and
behavior_pack/behavior.json and treats a missing file as "no dynamic voxels" (see Dynamic voxels).
A behavior pack without a resource pack raises -- the action knows how to move but not what it
looks like.

world takes one of three forms (size comes from the `.npy` shape or `world.size`, each axis 1..1024):

    {"source": "world.npy"}                            uint8 / uint16 (X, Y, Z), block ids 0..2048,
                                                       indexed [x, y, z]; old uint8 files are widened automatically
    {"source": "height.png", "size": [X, Y, Z], ...}   greyscale height; row is z, column is x;
                                                       "maxh": 20 maps grey 0..255 to height 0..maxh,
                                                       and the topmost cell of each column becomes
                                                       "surface" (optional)
    {"gen": "flat" | "hills" | "caves", "size": [X, Y, Z], ...}
                                                       flat: top; hills: base, amp, seed;
                                                       caves: hills with carved tunnels (threshold)

Each axis is 1..1024 and any positive integer is accepted, not only multiples of 16. Internally the
engine pads every axis up to a multiple of 16 (padded cells are air) while the logical boundary keeps
the real size, so padded cells are never rendered; scenes that omit a size keep the legacy
128x96x128. For `.npy` the array shape decides the size and a conflicting `world.size` raises; for
generators and height maps, omitting `world.size` also keeps the legacy 128x96x128. Sizes or view
distances above 1024 raise at load/construction time.

light is either {"source": "light.npy"} -- an (X, Y, Z, 2) array of sky and block light -- or
absent, in which case it is built for you: sky light 15 down any unobstructed column, then
sideways decay; block light spreads out from every block whose entry carries "light".

blocks.json:

    {"blocks": [
      {"id": 1, "name": "stone", "tex": "tex/stone.png"},
      {"id": 3, "name": "grass", "+y": "tex/grass_top.png", "-y": "tex/dirt.png",
                                 "+x": "tex/grass_side.png", "-x": "tex/grass_side.png",
                                 "+z": "tex/grass_side.png", "-z": "tex/grass_side.png"},
      {"id": 4, "name": "torch", "color": [255, 214, 120], "light": 14}]}

    +x / -x / +y / -y / +z / -z  per-face textures (+X, -X, +Y top, -Y bottom, +Z, -Z)
    tex                  a single texture shared by all six faces
    top / side / bottom  legacy three-face keys, still accepted: a missing +y uses top,
                         a missing -y uses bottom, missing side faces use side; then tex,
                         then color
    color                [r, g, b], used when no texture is given
    light                0..15 block-light emission
    size                 block edge length in cells, 1..32, default 1 (see Block sizes)

Missing files are not fatal: no texture means a palette colour, so the scene still renders.

Big worlds have a real resource cost: a fully dense 1024x1024x1024 world needs about 8.6 GB of GPU
3D textures just for voxels, block/instance ownership, sky/block light and the distance field, plus
CPU arrays and build time; a 16 GB GPU/RAM machine may fail to allocate it. Pick the size you
actually need instead of maxing it out. The 1024 cap is a 3D-texture/implementation compromise, not
an int32 limit.


Texture mip-mapping
-------------------
Block-atlas textures (blocks.json) get mip-mapping by default to fight shimmer/moire at distance:

- On load, numpy builds a 16→8→4→2→1 pyramid by 2x2 box filtering: RGB is alpha-weighted (fully
  transparent pixels never darken the colour) and alpha is averaged on its own.
- The atlas is an RGBA8UI integer texture, which cannot use hardware mipmaps/filtering, so all
  five levels are packed as 16x16 tiles into one 2D atlas: tile index = original tile + lod *
  base tile count (demo has 30 base tiles -> 150 tiles in a 16-column 256x256 atlas; 130 block
  IDs / 780 base tiles -> 3900 tiles in a 64-column 1024x1024 atlas; block ID 2048 / 12294 base
  tiles -> 61470 tiles in a 256-column 4096x4096 atlas).
- The number of columns is the smallest power of two >= sqrt(total tiles); the shader maps a tile
  index to row/column with bit operations: `((L & (TEXCOLS-1))*16 + x, (L >> TEXSHIFT)*16 + y)`
  and fetches the exact texel with `texelFetch(usampler2D, ivec2, 0)` -- no filtering/wrap, so
  tiles cannot bleed into each other. `TEXCOLS/TEXSHIFT` are injected before compilation; an atlas
  larger than GL_MAX_TEXTURE_SIZE fails loudly instead of rendering wrong.
- At a hit the shader derives LOD itself: world width of a pixel = hit distance / fl, divided by
  the incidence cosine to get the surface step, then divided by face world extent / 16 (custom
  block sizes work automatically); take the max of the u/v directions, log2 gives level 0..4,
  and `texelFetch` fetches the two tiles, blended by the fractional part (trilinear).
- Applies to the block-texture atlas `u_tex` only; .vox models shade by palette lookup per voxel
  and never touch this texture, so they are unaffected. This change only moves where tiles are
  stored: every mip tile of legacy scenes is byte-identical, and pixel/depth regression is 0 diff.
- Switch: `"render": {"mip": false}` in scene.json or `eng.mip = 0` at run time; off falls back
  to the pre-mip texture sampling path. Pixels with LOD=0 (less than one texel per pixel) keep
  their sampling unchanged; only distance changes. Measured: ~65% of far-field
  pixels change and 0% of near pixels, horizontal high-frequency noise roughly halves
  (3.78 -> 1.81), and the cost is in the noise (0-1% vs mip off; 4K's 2% median is noise).


Loader API
----------
    build_macro(W3D)                 -> MACRO, 16^3 occupancy; never build this by hand
    load_atlas(base, blocks=None)    -> TEXS, TEXA, S_FACE, emissive ids, name map
    load_sizes(base, blocks=None)    -> {block id: (sx, sy, sz)} floats, only for ids whose size != 1
    build_blocks(W3D, sizes=None)    -> BID, BTAB (no sizes means BID all zeros, a 1x1 dummy table)
    build_light(W3D, emissive=None, extra=None) -> LIGHT, BLIGHT (instances occlude, pass extra)
    load_vox(path)                   -> .vox voxel indices + 256-color palette
    build_instances(W3D, models, insts, base) -> IID, MINS, MODELS, PAL
    load_appearance(path)            -> list of looks (model, k, tint, palette, rots)
    load_behavior(path, looks)       -> list of entities; an unknown look raises here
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
6. World size is no longer hard-coded in the shader: before compiling, the engine injects
   `WX/WY/WZ`, the brick/mask dimensions `GX/GY/GZ` and `MX/MY/MZ`, and the view-distance
   constants `FARFOG`, fog start/slope `FOG0/FOGK` and step cap `MAXIT` from the scene size
   (`.npy` shape or `world.size`). Each axis is 1..1024 and padded to a multiple of 16 internally;
   view distance is 1..1024 with default 80. Default 128x96x128 / view-distance-80 constants are
   equivalent to the previous release, so output and performance are unchanged. Render resolution
   defaults to 480x300 and can be overridden per engine via `rw=`/`rh=` or from the command line
   with `--res W H` (W must be divisible by 8 and H by 4, otherwise it fails loudly).
7. Block textures are a 2D RGBA8UI atlas, not a texture array: the five mip levels are packed
   as 16x16 tiles into a square grid (power-of-two columns TEXCOLS), tile index = base tile + lod
   * base tile count u_txn; sampling always uses texelFetch at explicit integer coordinates and
   LOD is computed in the shader from pixel angle x distance. Avoiding a texture array sidesteps
   Intel's 2048-layer cap. Block IDs are fixed to range 0..2048 (0 = air); W3D is uint16 / R16UI
   and range-checked. Block ID 2048 needs 61470 mip tiles -> a 256-column 4096x4096 atlas
   (64 MB), subject only to the 2D GL_MAX_TEXTURE_SIZE check (16384 here). If you change the tile
   size (16), update the level count and constants such as `16>>l0` and `16.0/(eu*cn)` together.

All of these live in the matching platform file under `shader/`; after editing press `F6` (or use
`--watch`) to hot reload, and run `python tools/check_shaders.py` as a compile check.


Performance
-----------

![Four measured resolutions — static preview of the 20-second FPS GIF](docs/assets/fps-demo-preview.png)

**20-second measured FPS demo:** [watch the GIF (~6 MB)](docs/assets/fps-demo.gif). Four 5-second segments — 480×300 → 1920×1080 → 2880×1800 → 3840×2160. The bottom-left badge is the live GPU frame rate measured with `GL_TIME_ELAPSED` during capture (it drifts with view and GPU clock state); the table below is the fixed-camera steady state. The only video release is the Bilibili video by 编程王国: [“什么?!纯Python代码的体素渲染引擎，核显，竟跑出2000多帧!”](https://www.bilibili.com/video/BV1y3C2zYEmi/).

Reproducible benchmark (shipped in the repo, engine untouched):

    python tools/bench.py
    python tools/bench.py --backend fragment --res 480x300 640x400   # test the fragment backend

The v1.6.0 `tools/bench.py` selects the latest platform release by default. On Windows/Linux the
compute backend uses the same path as the table below, so the numbers stay comparable to v1.5.2.
`--backend fragment` validates the GL 4.1 backend on Windows but **does not represent Apple M1 frame
rates**; measure on the Mac with `python tools/macOS-smoke.py` (or run bench there).

Every visual asset in this README is generated by a script — no manual redrawing:
    python tools/bench.py --json docs/assets/benchmark.json        # optional: refresh benchmark data (best on a cool GPU)
    python tools/make_readme_assets.py --version 1.6.0             # poster + 3 SVGs + GIF/preview (~1 min)
    python tools/make_readme_assets.py --version 1.6.0 --skip-gif  # poster + SVGs only (~1 s)
Outputs: `docs/assets/performance-poster.png`, `docs/assets/fps-demo.gif`, `docs/assets/fps-demo-preview.png`, and `docs/assets/diagrams/rabbit-jump-{hierarchy,layout,flow}.svg`. The poster reads `docs/assets/benchmark.json` and `docs/assets/hero-frame.jpg`; SVG templates live in `tools/svg_templates.py`; the GIF captures the current platform release directly.

Development machine Intel Arc 140T integrated GPU, `scenes/demo_big`, fixed camera `[64, 42, 8]` / yaw 0 / pitch 0.36, default world, view distance 80, AO + skip16 + SDF + MIP on. Each resolution gets its own standalone GL context; after a 3-second sustained warmup, one `GL_TIME_ELAPSED` query wraps 30 `render()` calls, 5 batches, median reported (pure GPU frame time):

| Resolution | Pixels | Median frame | FPS |
|---|---:|---:|---:|
| 480×300 | 144,000 | 0.461 ms | 2168.2 |
| 640×400 | 256,000 | 0.765 ms | 1307.0 |
| 1920×1080 | 2,073,600 | 5.238 ms | 190.9 |
| 2880×1800 | 5,184,000 | 12.110 ms | 82.6 |
| 3840×2160 | 8,294,400 | 19.478 ms | 51.3 |

Why the sweep goes **4K → 2.8K → 1080p → 640×400 → 480×300**: a 480×300 frame is so short that an integrated GPU may finish the test before its clocks ramp. Running the heavy resolutions first keeps it at boost clocks, which puts 480×300 in the 2000+ FPS class. Sweeping low-to-high on a cold GPU can report ~700 FPS instead — that is a power-state difference, not a slower shader (the GIF badge behaves the same way during capture). On your machine, trust your own `tools/bench.py` run.

Frame rate swings with the view because average ray length changes: nearby ground is hit after a few cells, while upward rays travel all the way to the 80-cell fog limit before giving up. Empty rays are what this engine actually costs.

<details>
<summary>View dependence, historical comparisons, instance and dynamic-instance costs (expand)</summary>

Development machine: Intel Arc 140T, 480x300 (144000 pixels, 4500 tiles of 8x4, claimed by a pool
of 256 persistent workgroups).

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

Scheduling and mip-mapping measurements (v1.3.0, demo_big, interleaved median pure-GPU time):

    v1.2.1 -> v1.3.0 (persistent workgroups + mip on)
    480x300     0.468 -> 0.480 ms (-2.5%)
    1920x1080   5.350 -> 5.303 ms (+0.9%)
    2880x1800  12.576 -> 12.167 ms (+3.4%)
    3840x2160  19.687 -> 19.872 ms (-0.9%, noise)

Persistent workgroups alone add roughly 3-5% at high resolution; mip on/off differs by 0-1%
(4K's 2% median difference is noise: the minima are practically identical). At 480x300 the
per-tile sync/atomic overhead makes it ~1-2% slower. An explored per-lane ray-compaction variant
(persistent ray slots + shared queue) was 25%+ slower on Intel Arc's SIMT due to sparse INIT
execution, so it was left out per the stop-loss rule.

v1.5.0 regression performance at the default world size and view distance 80 (demo_big, no
instances, paired alternating median, pure GPU time):

    Resolution     v1.4.0                  v1.5.0                  Change
    480x300        0.4929 ms (2028.6 fps)  0.4908 ms (2037.4 fps)  +0.4% (noise)
    1920x1080      5.771 ms (173.3 fps)    5.794 ms (172.6 fps)    -0.4% (noise)
    2880x1800      13.088 ms (76.4 fps)    12.854 ms (77.8 fps)    +1.8% (noise)

In other words the default frame rate is unchanged from the previous release: parameterizing world
size and view distance adds no cost to legacy scenes. Custom view distance only costs extra empty
ray steps (demo_big, 480x300, same view): view distance 80 is about 2243 fps, 160 about 1568 fps,
320 about 1099 fps and 1024 about 414 fps; more sky in the view and a longer distance make the drop
more visible. That is expected, and the default 80 is untouched.

v1.5.1 all-2D-atlas regression performance (demo_big, no instances, default world/view distance;
paired frame-by-frame alternating median frame-time ratio against v1.5.0's texture array, which
cancels background machine load):

    Resolution     new/old frame time    Change
    480x300        0.9984                -0.16% (about 0.485 ms / 2060 fps)
    1920x1080      1.0064                +0.64%
    2880x1800      1.0002                +0.02%

All three are within noise; no measurable slowdown. The only extra cost of the 2D atlas is a few
integer bit/address operations per hit pixel.

v1.5.2 block-ID-2048 regression performance (W3D widened from uint8 to uint16 / R16UI; demo_big,
no instances, default world/view distance; paired frame-by-frame alternating median frame-time
ratio against v1.5.1):

    Resolution     new/old frame time    Change
    480x300        0.9982                -0.18%
    1920x1080      0.9997                -0.03%
    2880x1800      0.9987                -0.13%

All three are within noise; no measurable slowdown. Only the W3D 3D texture grew from 1 to 2 bytes
per cell; the instruction count is unchanged.

What model instances cost (paired/interleaved measurement, pure GPU time with a finish):

    no instances in the world                 -0.4%, i.e. noise (the branch is not compiled in)
    a screen-filling wall of models vs blocks  +20% time -> frame rate x0.83
    a handful of distant instances             not measurable

In other words: unless the whole screen is model geometry, the feature is essentially free.

What dynamic instances cost (same method):

    1 instance     +2.6%
    3 instances    +6.6%
    32 instances   +19% (frame rate x0.84)

They take a different route from static instances: a static instance lives in the world grid, so
its cost shows up where the ray crosses its cells; a dynamic instance scans the instance table once
per pixel, so its cost shows up with how many instances stand in front of you. 32 is the cap and
the worst case.

</details>


Limitations
-----------
- Terrain is axis-aligned blocks only: sizes can be any float, but orientation is always axis
  aligned. Other shapes come from .vox instances. Dynamic instances rotate freely on any axis
  (yaw/pitch/roll); static instances stay limited to multiples of 90 degrees. Neither supports
  non-uniform scaling or translucency inside a model
- No CSG: two pieces of geometry just intersect, there is no boolean operator, and instances are
  not even allowed to overlap each other
- World axes are 1..1024 each and view distance is 1..1024 (default 80); there is no streaming/chunking, and a full 1024^3 world is heavy on VRAM/RAM; render resolution defaults to 480x300 and can be changed with `--res W H` or constructor args `rw=`/`rh=` (compute: W divisible by 8, H by 4; fragment: any positive integers)
- The macOS fragment backend (first release) supports the static-world core only: static model instances (IID) and dynamic instances/voxels (DYNV/ENT) raise a clear error, and `--stat` is disabled with a notice; run those scenes on the Windows/Linux compute backend
- Release packages must keep `shader/` next to the engine program; this is no longer a bare single `.py`
- No frustum or tile culling; every pixel is recomputed every frame
- Blended faces rely on alpha accumulation, so only a limited number of layers stack up before
  the ray terminates at 0.95
- Hard shadows only (face orientation x light value x AO); no soft shadows
- Dynamic instances are capped at 32, entirely opaque, and get neither AO nor shadow casting; the
  built-in motions are only stand still, bob, orbit and spin. Spin is continuous (around the
  vertical axis or per-axis angular velocity). For anything else, compute the position yourself
  and call dyn_set
- Dynamic voxels do not enter the geometric acceleration structures with the world, so they can
  pass through blocks; collision and pathfinding are yours to write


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

Q: Are those thousands of fps in the title bar real?
A: They didn't used to be. Back then every frame was read back to the CPU, scaled by pygame and
   blitted, so the number measured that CPU path. Now the window is the GL context and the finished
   texture is drawn straight to it -- no readback, no CPU -- so the title bar is a real frame rate
   (about 500-1000 fps at 960x600 on the development machine, varying with whether the window is
   occluded). For pure GPU time, insert a finish to force synchronization.


License
-------
GNU General Public License, version 3 (GPLv3).

You may use, study, modify and redistribute this engine, including commercially, provided that
whatever you distribute that contains it is also released under the GPL with its source
available. Shipping it inside something closed-source needs a separate commercial license from
the author.

Copyright (C) 2026 ProgrammingCreative