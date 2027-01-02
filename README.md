BoundLopeGL
===========
一个纯 GPU 的体素光线追踪渲染引擎：Windows/Linux 走 OpenGL 4.3 compute，macOS 走 OpenGL 4.1
fragment 后端（v1.6.0 跨平台版本，着色器全部外置在 `shader/`，支持扩展与热重载）。

compute 路径整屏像素一次 dispatch：一个线程 = 一个像素 = 一条射线；fragment 路径用一个全屏三角形，
一个片元 = 一个像素 = 一条射线。没有顶点缓冲（只有 present 的全屏三角形），没有传统光栅化几何。

名字里的 Bound 是包围盒（bounding box），也是兔子的蹦——射线不逐格爬，是一级一级跳过去的。


![BoundLopeGL 性能海报（Intel Arc 140T，compute 后端实测）：4K 51 FPS，1080p 191 FPS，纯 Python 体素光线追踪](docs/assets/performance-poster.png)

> 三秒看懂：480×300 **2168 FPS** · 1080p **191 FPS** · 2880×1800 **82.6 FPS** · 4K **51.3 FPS**（Intel Arc 140T 核显，固定机位实测）。20 秒实测帧率 GIF 与复现命令见[性能](#性能)。

**v1.6.0 一图看懂**

![三级兔跳结构：16³ 粗盒 → 4³ 块位掩码 → 1³ 精确格](docs/assets/diagrams/rabbit-jump-hierarchy.svg)

*图：Windows/Linux 的 GL 4.3 compute 与 macOS 的 GL 4.1 fragment 共用同一套三级兔跳算法（矢量图由 `tools/make_readme_assets.py` 生成）；主循环流程和 64-bit 位布局见 [docs/rabbit-jump-raytracing.md](docs/rabbit-jump-raytracing.md)。*


特性
----
- 三级跳跃：16³ 粗盒 → 4³ 块位掩码 → 1³ 逐格精算
- 4³ 掩码打成 64 位整数，整张表 192 KB 常驻 L2；每个工作组把附近 4×4×4 窗口预载进共享内存
- 两种可选的安全跳跃：SDF 距离场（chamfer 1/√2/√3 两遍扫描）、4 格/16 格距离场金字塔
- 逐像素：面法线光照 + 天光/方块光双通道（各 0..15）+ 角点插值 AO + 贴图集采样
- 方块六面独立贴图：+X/-X/+Y/-Y/+Z/-Z 各自一张图；旧的 top/side/bottom/tex 自动兜底，旧场景不用改
- 方块贴图使用 2D 图集（16×16 图块方阵，每行 2 的幂）：不再申请纹理数组，不受 Intel 2048 层上限
  限制；130 个方块 ID 只需 1024×1024 图集，全部用整数 texelFetch 精确取图块
- 方块 ID 上限提高到 2048（0=空气）：W3D 改为 uint16，GPU 侧是 R16UI 3D 纹理；2048 号方块需要
  61470 个 mip 图块，2D 图集 256 列 4096×4096（64 MB）；超过 2048 直接明确报错
- 透明面按距离累加 alpha，累积不透明度到 0.95 提前收束
- 输出一张 RGBA8 纹理：RGB 是颜色，A 是命中距离 / 视距，雾深白送
- 最多 32 个带朝向、带面部贴图的可动 SDF 盒，走同一条射线求交
- 场景是数据不是代码：一个场景目录（json + PNG）就够，不用改 Python
- 自定义方块大小：一格可以属于一个更大的方块（整数倍、按倍数对齐），贴图铺满整个块面而不是
  逐格重复
- 任意体素形状：MagicaVoxel 的 .vox 直接当实例导进来。塞进一格就是"任意形状的方块"，跨几格
  就是"任意形状的物体"，同一套代码；朝向只收 90° 的整数倍。世界里没有实例时，这段分支连编
  都不编进着色器，纯地形场景零代价
- 动态体素：模型可以每帧动。长相放资源包（resource_pack/appearance.json），动作放行为包
  （behavior_pack/behavior.json），位置是浮点数。它不占世界格子、不进距离场，所以动起来不用
  重建任何表，每帧只重写 1.5 KB 的实例表
- 自定义世界大小与视距：世界三轴各自 1..1024（`.npy` 按数组形状，生成器/高度图按 `world.size`），
  视距 1..1024、默认 80（`scene.json` 的 `render.view_dist` 或命令行 `--view-dist`）；默认 128×96×128、
  视距 80 的旧场景输出和性能不变
- v1.6.0 跨平台：主程序不再内嵌 GLSL，按平台从 `shader/` 读取外部文件；Windows/Linux 保留 GL 4.3
  compute 后端，macOS 新增 GL 4.1 fragment 后端（首版静态世界核心：静态实例和动态实例会明确报错）
- 扩展系统：`extensions/*.py` 自动发现，写 `def register(api): ...` 即可；提供 `on_frame`/`on_key`/
  `on_unload`/`command`/`state`/`capabilities`，支持模块热重载、状态保留、失败回滚
- 着色器热重载：直接改 `shader/` 下对应平台文件，按 `F6` 或开 `--watch` 自动重编译；失败保留旧 program
- 开发者快捷键：`F5` 全部重载、`F6` 只重载 shader、`F7` 只重载扩展


目录结构
--------
仓库里

shader/boundlope-compute-Windows-Linux.glsl          Windows/Linux 主着色器（GL 4.3 compute）
shader/boundlope-present-vert-Windows-Linux.glsl     Windows/Linux present 顶点
shader/boundlope-present-frag-Windows-Linux.glsl     Windows/Linux present 片元
shader/boundlope-fragment-macOS.glsl                 macOS 主着色器（GL 4.1 fragment）
shader/boundlope-present-vert-macOS.glsl             macOS present / 全屏顶点
shader/boundlope-present-frag-macOS.glsl             macOS present 片元
tools/build_release.py                               生成三个平台发布文件 + dist 目录/zip + SHA-256
tools/check_shaders.py                               编译检查全部平台 shader（GL 4.1 + GL 4.3）
tools/macOS-smoke.py                                 macOS 实机冒烟：报告 + 截图
tools/bench.py                                       可复现 GPU 基准（支持 --backend/--shader-dir）
tools/make_readme_assets.py                           一键重生成 README 海报 / GIF / 预览 / 三张 SVG
tools/svg_templates.py                                三张兔跳 SVG 模板（改图改这里，不手改生成物）
docs/assets/                                         生成器读写的视觉资产（benchmark.json / hero-frame.jpg / png / gif / svg）
extensions/hello.py                                  扩展示例（自动发现、热重载、state）
docs/CROSS_PLATFORM.md                               跨平台架构、后端差异、构建与验证
docs/EXTENSIONS.md                                   扩展 API、热重载、能力判断

引擎文件里（运行平台 .py + 同目录 shader/ 即可，不再内嵌 GLSL）

_pack_m4      体素表 → 4³ 块位掩码（bit = lx + 4*ly + 16*lz）
_m4_tex_bytes 掩码表 → RG32UI 2D 纹理字节（fragment 后端用，GL 4.1 没有 SSBO）
_atlas_dims   方块贴图 2D 图集尺寸计算（cols 取 2 的幂，超 2D 纹理上限报错）
_pack_atlas2d mip 图块数组 → 2D 图集（图块号换算成行列，未用槽留 0）
_sdf_sweep    chamfer 1/√2/√3 两遍扫描，到最近实体的距离（只低估，不高估）
_sdf_full     全图重算距离场
_sdf_patch    改一格只重算半径 16 的窗口、写回半径 8，结果等价于全图重算
_pyr_down     距离场降一层
_pyr_build    建 4 格层和 16 格层
_pyr_tex      距离场 → R8UI 纹理（必须整数格式，R8_UNORM 会被插值毁掉）
_build_src    读取平台 shader 文件、注入尺寸/视距常量、按场景剥离 INS/DYN/MOD 分支
BoundLopeGL   渲染器类：sync 世界 / render 一帧 / read 取回像素 / release 释放 /
              reload_shaders 热重载 shader / spawn、dyn_tick、dyn_set、dyn_clear 管动态实例（compute）
_Blit         present 全屏三角形程序包装（外部 shader，支持 reload/draw/release）
ExtensionAPI / ExtensionManager  扩展 API 与自动发现/热重载管理器

数据层（在引擎下面，引擎本身从不读场景文件，只读 shader/）

build_macro(W3D)                 体素表 → 16³ 粗盒占用表，省得有人手算
load_atlas(base, blocks=None)    blocks.json + PNG → TEXS、TEXA、S_FACE、发光 id、名字表
load_sizes(base, blocks=None)    blocks.json 里的 size → {方块 id: (sx, sy, sz)} 浮点
build_blocks(W3D, sizes=None)    尺寸 → (BID, BTAB)：每格归哪个方块，外加着色器要的盒子表
load_vox(path)                   MagicaVoxel 的 .vox → 体素索引（1..255）+ 256 色调色板
build_instances(W3D, models, insts, base)
                                 scene.json 的 models/instances → IID、MINS、MODELS、PAL
load_appearance(path)            资源包 → look 列表：模型、k、tint、palette 覆盖、要烘的朝向
load_behavior(path, looks)       行为包 → 实体列表；引用了不存在的 look 就在这里报错
build_light(W3D, emissive=None)  天光与方块光，各 0..15
load_world(spec, base=".")       .npy / PNG 高度图 / 生成器 → W3D
load_scene(path)                 场景目录 → 一个包：数组 + 相机 + 太阳 + 开关
make_engine(ctx, bundle, ..., backend=None, shader_dir=None)
                                 包 → 现成的渲染器（可选后端与 shader 目录）
demo_scene()                     同样的包，纯内存生成，不需要任何文件

运行入口（运行平台发布 .py 文件时背后就是它）

main(argv=None)                  场景目录、窗口尺寸、命令行选项、键盘相机、每帧渲一次、扩展与热重载
_gl_blit(ctx, shader_dir=None, backend=None)  返回 _Blit 对象（兼容旧调用入口）


运行环境
--------
- Windows / Linux：OpenGL 4.3 以上的显卡（compute shader + image load/store），走 GL 4.3 compute 后端。
  开发机是 Intel Arc 140T，AMD、NVIDIA、Intel 都能跑
- macOS：OpenGL 4.1 Core（macOS 能提供的最高版本），走 GL 4.1 fragment 后端；首版支持静态世界核心，
  不支持静态模型实例、动态实例/动态体素与 `--stat`（会用明确错误/提示说明）
- Python 3.10 以上
- 依赖包：moderngl 5.x、numpy、numba、pillow、pygame-ce

pygame-ce 负责开窗口和收键鼠。窗口本身就是一个 GL core 上下文（compute 后端用 4.3，fragment 后端用
4.1），引擎直接在里面算、直接往里贴，所以画面不经过 CPU。显卡/驱动给不出所需 core 上下文时会自动退回
“读回像素交给 pygame 显示”的老路，画面一样、帧率低不少，会打印一行提示。


装环境
------
没有“装个包再 import”这条路，这是一个下载下来直接运行的程序。两种拿法，依赖都自己装。

整仓库（代码 + 着色器源码 + 文档 + requirements + 场景）：

    git clone <仓库地址> BoundLopeGL
    cd BoundLopeGL
    pip install -r requirements.txt

只要平台发布包（Releases 里的 `BoundLopeGL-v1.6.0-<Platform>.zip`）：

    解压后保持目录完整，里面已经有平台程序、shader/、extensions/、scenes/：
    pip install -r requirements.txt

v1.6.0 起发布物不再是裸 `.py` 单文件；**平台程序必须和 `shader/` 放在一起**。历史
`BoundLopeGL-release-v1.5.2.py` 等旧版本文件保持原样，不受影响。

虚拟环境可选，只是别把全局 Python 搞脏：

    python -m venv .venv
    .venv\Scripts\activate            # Windows
    source .venv/bin/activate         # macOS / Linux


跑起来
------
**运行对应平台的发布文件**（Windows 用 `-Windows`，Linux 用 `-Linux`，macOS 用 `-macOS`）：

    python BoundLopeGL-v1.6.0-Windows.py scenes/demo    # Windows
    python BoundLopeGL-v1.6.0-Linux.py scenes/demo      # Linux
    python BoundLopeGL-v1.6.0-macOS.py scenes/demo      # macOS

**`shader/` 必须和程序在一起，`scenes/` 必须一起下载。** 推荐直接从 Releases 下载平台 zip；从仓库
根目录运行也可以，根目录已有完整 `shader/` 与 `extensions/`：

    BoundLopeGL-v1.6.0-Windows.py
    shader/           平台对应的 .glsl（缺失会明确报错）
    extensions/       hello.py 与你的扩展
    scenes/
      demo/           scene.json、blocks.json、tex/*.png
      demo_big/       同上，方块是 4 格大的

窗口起来以后：

    W A S D        贴地前后左右移动
    空格 / Shift    上升 / 下降
    移动鼠标        转头（光标锁在窗口里，不用按住任何键）
    F5              重载全部（shader + 扩展）
    F6              只重载 shader
    F7              只重载扩展
    Esc / Q         退出

帧率实时显示在标题栏上。启动比帧率看起来的慢：第一帧之前距离场要在 CPU 上建一遍（有 numba
是几秒，没有大概一分钟），之后每一帧都是 GPU 在干活。

换任意场景目录都行，窗口尺寸可选；命令行还支持 `--res`、`--view-dist`、`--backend`、`--shader-dir`、
`--extensions`、`--extension`、`--no-extensions`、`--watch`：

    python BoundLopeGL-v1.6.0-Windows.py scenes/demo_big
    python BoundLopeGL-v1.6.0-Windows.py scenes/demo 1280 800
    python BoundLopeGL-v1.6.0-Windows.py scenes/demo 1280 800 --res 960 600
    python BoundLopeGL-v1.6.0-Windows.py scenes/demo 1280 800 --view-dist 160
    python BoundLopeGL-v1.6.0-Windows.py scenes/demo --watch        # 自动检查 shader/扩展变更
    python BoundLopeGL-v1.6.0-Windows.py scenes/demo --backend fragment   # 在 Windows 上测试 fragment 后端
    python BoundLopeGL-v1.6.0-macOS.py scenes/demo --shader-dir shader

引擎默认按 480×300 渲染，窗口只是把它放大；想改渲染分辨率就加 `--res 宽 高`。compute 后端要求宽能被
8 整除、高能被 4 整除（比如 `--res 960 600`）；fragment 后端允许任意正整数。FOV 会按新宽度自动重算焦距，
画面比例不变。放大这一步在显卡上做：窗口本身就是 GL 上下文，算完的那张纹理直接由外部 present shader
的铺满屏三角形贴上去（最近邻采样），CPU 一个像素都不碰。所以窗口开大几乎不花钱，标题栏那个帧率就是
真实出帧速度，不是 CPU 循环计数。视距默认 80 格，也可以加 `--view-dist N`（1..1024）或在场景
`render.view_dist` 里改；它只影响雾、截断和空走射线的步数，不影响默认 80 的旧场景。


改着色器
--------
着色器不再内嵌在引擎里，全部在 `shader/` 目录，按平台/角色分文件：

    Windows / Linux (GL 4.3 compute)
      shader/boundlope-compute-Windows-Linux.glsl
      shader/boundlope-present-vert-Windows-Linux.glsl
      shader/boundlope-present-frag-Windows-Linux.glsl
    macOS (GL 4.1 fragment)
      shader/boundlope-fragment-macOS.glsl
      shader/boundlope-present-vert-macOS.glsl
      shader/boundlope-present-frag-macOS.glsl

改渲染只要两步：编辑对应平台文件，然后按 `F6` 热重载（或启动时加 `--watch` 自动监测）：

    # 1. 编辑 shader/boundlope-compute-Windows-Linux.glsl（或 macOS 那份）
    python BoundLopeGL-v1.6.0-Windows.py scenes/demo --watch

热重载会重新读取当前后端的所有相关 shader 并编译；**编译失败时旧 program 保持生效**，终端会打印
错误和 traceback。`F5` 是 shader + 扩展全部重载，`F7` 只重载扩展。也可以直接调
`eng.reload_shaders()` / `blit.reload()`。

不再需要 `tools/embed_shader.py` 同步；旧 `shader/boundlope.glsl` 与 `tools/embed_shader.py`
已废弃，v1.6.0 完成后移除（期间保留为历史文件，运行时不读取）。改完跑一次编译检查：

    python tools/check_shaders.py

`//@INS_BEGIN@`、`//@DYN_BEGIN@`、`//@MOD_BEGIN@` 这几对标记仍是编译期剥离用的，别删——
没有实例或没有动态体素时，引擎靠它们把整段代码摘掉；它们在 .glsl 里就是普通注释，不影响编译。
fragment 后端首版剥离后只保留静态世界核心；静态实例/动态实例分支会被移除，并且引擎会拒绝对应输入。

扩展放 `extensions/*.py`，写 `def register(api): ...` 即自动发现；详见 `docs/EXTENSIONS.md`。
跨平台后端差异、构建发布与 macOS 验证见 `docs/CROSS_PLATFORM.md`。


从自己的脚本里用引擎
--------------------
这个文件是"程序"，不是一个规规矩矩的模块，所以按路径加载它，名字随你起——文件名里带连字符也照样
能加载：

    import importlib.util, moderngl, sys
    spec = importlib.util.spec_from_file_location("blg", "BoundLopeGL-v1.6.0-Windows.py")
    blg = importlib.util.module_from_spec(spec); sys.modules["blg"] = blg; spec.loader.exec_module(blg)

    ctx = moderngl.create_standalone_context(require=430)     # compute 后端
    eng = blg.BoundLopeGL(ctx, W3D, LIGHT, BLIGHT, MACRO, TEXS, TEXA, S_FACE)
    # 或 macOS fragment 后端：
    # ctx = moderngl.create_standalone_context(require=410)
    # eng = blg.make_engine(ctx, scene_bundle, backend="fragment")

    eng.render(cam=(64.0, 30.0, 64.0), yaw=0.0, pitch=1.2,
               OX=0, OZ=0, LD=(0.4, -0.8, 0.3),
               sheep=[], ao=True, skip=True, fl=330.0)

    rgb = eng.read()      # (480, 300, 3) uint8，行 0 是画面底部
    dep = eng.dep         # (480, 300) float32，每像素命中距离

世界改了以后调一次 eng.sync(W3D, LIGHT, BLIGHT, MACRO, BID, BTAB)：掩码和距离场一起更新（距离场
只重算改动点附近的窗口）。构造函数已经 sync 过一次，所以第一次 render 就有画面。BID/BTAB 不传
就维持原来的方块盒子。


接口
----
BoundLopeGL(ctx, W3D, LIGHT, BLIGHT, MACRO, TEXS, TEXA, S_FACE,
            sdf=True, pyr=False, skip16=True, stat=False, BID=None, BTAB=None,
            IID=None, MINS=None, MODELS=None, PAL=None, DYNV=None, ENT=None,
            rw=None, rh=None, wg=None, mip=True, view_dist=FARFOG,
            shader_dir=None, backend=None)

    ctx        compute 后端要 require=430；fragment 后端要 require=410
    shader_dir shader/ 目录；None 时按 程序旁 shader/ → 当前目录 shader/ 查找（也读 BOUNDLOPE_SHADER_DIR）
    backend    'compute' / 'fragment' / None（按平台自动：macOS=fragment，其余=compute）
    sdf      C 分支：距离场跳跃，默认开
    pyr      D 分支：金字塔跳跃，默认关（依赖 sdf）
    skip16   A 分支：16³ 粗盒跳跃，默认开
    stat     统计计数器（每像素一次原子加，很慢，只用来量数据）
    BID      uint16 (X, Y, Z)，每格归哪个自定义方块，0 就是普通格，由 build_blocks 生成
    BTAB     float32 方块表，每块两个纹素（原点、三轴边长），同样由 build_blocks 生成
    IID      uint16 (X, Y, Z)，每格归第几个模型实例，0 就是没有实例，由 build_instances 生成
    MINS     float32 实例表，每实例 4 个纹素（包围盒原点、占几格、z 偏移/调色板行/每格体素数）
    MODELS   uint8 (D,H,W)，所有模型的体素沿 z 堆在一张 3D 纹理里，值是调色板索引，0 是空
    PAL      uint8 (行,256,4)，一个模型一行调色板
    DYNV     {look: {朝向: (z 偏移, 调色板行, 每格体素数, sx, sy, sz)}}，由 build_instances 生成：
             每个动态 look 声明的朝向都已经烘好了
    ENT      行为包里的实体列表（load_behavior），构造函数不强制要，main() 拿它去 spawn
    rw, rh   内部分辨率，默认 480×300（compute 宽须整除 8、高须整除 4；fragment 任意正整数）
    wg       持久工作组数，默认 256；每帧固定发射这么多组循环抢 8×4 tile（性能调优用）
    mip      贴图 MIP 金字塔开关，默认 True；运行时改 eng.mip = 0/1 可随时切换，0 关闭 MIP（贴图采样回到旧做法）
    view_dist 视距（格），1..1024，默认 80；雾的起点/斜率、步数上限、深度解码都跟着它走。也读场景
             render.view_dist；默认 80 时保留旧版精确常数，输出和性能不变

    传了 IID 才会把实例那段分支编进着色器；一个实例都不传时编译的是没有实例的版本，
    跑起来跟没有这个功能时一模一样（实测 ±0%）。反过来，建引擎时没实例、后面 sync 再塞
    实例会报错——着色器里没那段代码，得重新 make_engine。

    动态分支同理，看 DYNV：传了就把逐像素的实例扫描编进去，不传整段剥掉，跟根本没有动态体素
    的版本逐像素一致、也不慢（实测九个视角 0 差异）。

spawn(name, pos=None, rot=None, motion=None, spin=None) → 下标
    造一个动态实例，返回句柄（就是 s.ents 的下标）。name 可以是行为包里的实体名，也可以是
    资源包里的 look 名。pos 是浮点格坐标（包围盒原点）。rot 可以是一个数（绕竖轴的角度，度）
    或 [yaw, pitch, roll] 三个欧拉角（度）：yaw 为 90 的整数倍且 pitch、roll 为 0 时走预烘
    体素，其它任意角度走自由旋转。motion 只覆盖这一个实例的动作。超过 32 个直接报错。

dyn_tick(dt)
    按各自的 motion 把这个实例推进 dt 秒。纯 CPU，几十个浮点数。

dyn_set(index, pos=None, rot=None)
    手动摆一个实例，绕过行为包——自己写 AI 就接这里。rot 同 spawn：一个数（绕竖轴）或
    [yaw, pitch, roll]，单位都是度。

dyn_clear()
    清掉所有动态实例。

sync(W3D, LIGHT, BLIGHT, MACRO, BID=None, BTAB=None, IID=None)
    世界真变了才调。重传三张体素纹理、重建 4³ 掩码；距离场走增量补丁，改动太多就全图重算。
    方块大小也变了就把 BID/BTAB 一起传进来，不然还是老的盒子。实例整体换了就传 IID（只支持
    建引擎时就有实例的引擎）。

render(cam, yaw, pitch, OX, OZ, LD, sheep, ao, skip, fl, dyn=None)
    cam     相机位置，浮点格坐标
    yaw     偏航，弧度
    pitch   俯仰，弧度；正值向下（fw.y = -sin(pitch)）
    OX, OZ  世界原点偏移，窗口跟着玩家走时用
    LD      平行光方向，单位向量，指向光源
    sheep   可动 SDF 盒列表 [(x, y, z, yaw), ...]，最多 32 个；空列表就是没有
    ao      环境光遮蔽开关
    skip    16³ 粗盒跳跃开关
    fl      焦距（像素），FL = (RW/2) / tan(FOV/2)
    dyn     None 就画行为包驱动的那批；给列表就这一帧完全听列表的：
            [("look", x, y, z, rot), ...] 或 [{"look": ..., "pos": ..., "rot": ...}]

read()
    读回一帧，返回 (480, 300, 3) uint8。注意 GL 原点在左下，行 0 是画面底部，要翻自己翻。
    距离靠 alpha 解码：dep = alpha × view_dist / 255（默认视距 80 时仍是旧版常数 80/255）。

release()
    释放引擎持有的全部 GL 对象。上下文归调用方管。


数据格式
--------
体素数组都是 [x, y, z] 顺序的 numpy 数组（上传成 texture3d 后内部按 (z, y, x) 采样）。

    W3D      uint16 (X, Y, Z)        方块 id，0 = 空气，范围 0..2048；X/Y/Z 各 1..1024，默认 (128, 96, 128)
    LIGHT    uint8  (X, Y, Z)        天光 0..15
    BLIGHT   uint8  (X, Y, Z)        方块光 0..15
    MACRO    int32  (GX, GY, GZ)     16³ 粗盒占用，0 = 空，非 0 = 盒里有东西；
                                     每维 = ceil(X/16)、ceil(Y/16)、ceil(Z/16)，由 build_macro 生成
    TEXS     uint8  (N, 16, 16, 3)   贴图集（每块 6 层），一格 16×16
    TEXA     uint8  (N, 16, 16)      对应 alpha
    S_FACE   uint8  (16, 16, 3)      单张面部贴图，取中心像素给可动盒的头上色
    BID      uint16 (X, Y, Z)        这一格归哪个自定义方块，0 = 普通格
    BTAB     float32 (H, W, 4)       方块表：每块两个纹素，先原点再三轴边长
    IID      uint16 (X, Y, Z)        这一格归第几个模型实例，0 = 没有实例
    MINS     float32 (H, W, 4)       实例表：每实例 4 个纹素——包围盒原点、(占几格)、
                                     (模型在 MODELS 里的 z 偏移、调色板行、每格切几刀)
    MODELS   uint8  (D, H, W)        所有模型的体素沿 z 堆起来，值 = 调色板索引，0 = 空
    PAL      uint8  (rows, 256, 4)   调色板，一个模型一行 256 个 RGBA

每个方块占连续 6 层：层号 = id * 6 + face，面的顺序按着色器真正采样的来——
0 = +X、1 = -X、2 = +Y（顶）、3 = -Y（底）、4 = +Z、5 = -Z。
每个面可以单独给图；TEXS / TEXA 至少要 (最大 id + 1) * 6 层（空气 id 0 也占 6 层透明）。
直接手工传 TEXS / TEXA 给引擎的调用方要按这个六层布局来；load_scene 读 blocks.json 会自动兼容旧写法。


方块大小
--------
方块可以不是一格大，尺寸是任意浮点。大小写在 blocks.json 的 "size" 里（默认 1，写 1.5 就是悬浮的
1.5 格；写 [2, 1.5, 3] 就是三轴各不同），由 build_blocks 落实成两样东西：

    BID     每格一个 uint16：这一格归几号方块，0 = 普通格
    BTAB    浮点表，每块两个纹素：先原点 xyz，再三轴边长 xyz

着色器读到编号就去表里取盒子、跟盒子求交，交点就是表面。所以 1.5 的块真的只有 1.5 宽，面可以落在
格子正中间。

块怎么占格子：

    - 占的格数按轴各算 ceil(边长)：1.5 占 2 格，4 占 4 格；
    - 只有整块区域都是同一个 id 才合并，块角对齐到自己格数的倍数（体积大的先抢，小的绕着塞）；
    - 合并不了的地方保持普通格（编号 0），不报错。

真正会看见什么，这就是跟"只管整数"的方案最大的区别：

    - 整数尺寸（2、4、8）严丝合缝：没有缝，表面位置和 1× 完全一致，所以 2× 的世界几何上等于
      1× 的世界；变的只是贴图比例——一整张图铺满整块面，而不是每格重复一次（平地实测：96% 的
      像素有变化，最大差 15/255，全部来自拉伸）；
    - 非整数尺寸会留下真实的缝，宽度 = ceil(边长) - 边长。1.5 的块两侧各有 0.5 的缝，平地上
      看着像细线，在断崖上看着像一道道槽；
    - 有缝之后实心世界就不封闭了：1.5 的点阵里竖着 0.5 宽的缝从底通到顶，射线直接穿出去看见
      天空。实测一整块实心平地：尺寸 1 和 2 是 0 个天空像素，尺寸 1.5 约 3% 的画面是天空。
      这是"方块之间真有缝"的正确结果，不是 bug——要封闭的世界就用整数尺寸；
    - 小于 1 的尺寸画出来是四周都留缝的小方块，在实心世界里等于能看穿地板。世界网格就是一格，
      方块不可能比它脚下的网格更密；
    - AO、光照、命中距离一律还是按格算：按整块面插值的版本试过并撤掉了，因为一个被挡住的角会
      摊到四分之一块面上，看着就是一块黑斑；
    - 一个块跨好几格时只贴一次面，半透明的块不会把自己的面反复叠上去。

不用尺寸的时候不花钱：BID 全 0，每格走原来那条路径，代价只是每次命中多一次纹理读加一次比较。
480×300 在 Intel Arc 140T 上实测：不带尺寸 1.277 ms/帧，带上这段判断 1.286 ms，4 格块的世界
1.304 ms——都在跑动噪声范围内。


模型实例（.vox，任意形状）
--------------------------
方块照旧是方块，但你可以把 MagicaVoxel 的 .vox 当"实例"放进去：一个实例 = 某几格里的一小团体素，
形状随你。同一套机制覆盖两种用法：

    k = 模型边长     模型正好塞满一格 → 任意形状的方块（16³ 的模型写 k=16）
    k < 模型边长     模型跨好几格     → 任意形状的物体（16³ 的模型写 k=8 就占 2×2×2 格）

求交分两步：射线先跟实例的包围盒做 slab 求交（跟方块盒子同一套算法），进了包围盒再在模型的体素
里走同一条 DDA。核心还是三级跳 + 逐格精算，没有第二套形状系统。

朝向只收 90° 的整数倍（0/90/180/270）。旋转不在着色器里做：Python 里 np.rot90 直接烘进体素数据，
所以着色器一行旋转代码都没有，也就没有旋转的额外开销。

场景里这么写：

    "models": {"球": "models/ball.vox", "斜面": "models/ramp.vox"},
    "instances": [
      {"model": "球",   "pos": [59, 13, 64], "k": 16, "rot": 0},
      {"model": "球",   "pos": [65, 13, 68], "k": 8,  "rot": 0},
      {"model": "斜面", "pos": [67, 13, 64], "k": 16, "rot": 90}]

    model    models 里的名字
    pos      包围盒左下角，整数格坐标（实例只能落在整格上，没有半格偏移）
    k        每格切几刀：模型体素边长 = 1/k 格。k 取模型边长就是"一格一个任意形状"
    rot      绕 y 轴 90° 的整数倍，不是 90 的倍数直接报错

规则和限制（全部在加载时检查完，不留到运行时）：

    - 实例占的格子里不能有地形，实例之间也不能重叠。一格只能归地形或者归一个实例，撞了直接
      ValueError —— 比每像素比最小 t 便宜得多，也更好查
    - 实例占几格 = ceil(模型边长 / k)，必须是整格
    - 模型体素只有"实心"和"空"两种，值是调色板索引；颜色来自 .vox 自带的 RGBA 块，透明度
      跟着调色板的 alpha 走
    - 所有模型沿 z 堆在同一张 3D 纹理里，总深度上限 1024（3D 纹理深度上限），超了报错
    - .vox 只读第一个 XYZI 块：一个文件里拼了好几个模型的话，拆开存
    - 模型也挡光、也进距离场和 16³ 粗盒。地下那一格的天光跟放一个同位置方块一模一样——实测
      1×1×1 的实心模型 vs 同位置普通方块：逐像素 0 差异、命中距离 0 差异

代价（480×300，Intel Arc 140T，插了 finish 的纯 GPU 时间）：

    世界里没有实例                 跟不带这个功能的版本一致（实测 −0.4%，在噪声里）
    一整面铺满视线的模型墙 vs 同形状的方块墙   +20% 时间，帧率 ×0.83
    远处零星几个实例                只影响它自己那几列像素，量不出来

最坏情况就是一整屏都是模型几何：每个像素多做一次包围盒 slab 求交加一段局部 DDA。铺满视野也只掉
17%，因为包围盒求交是常数代价，往往比一格一格走过去还便宜。


动态体素（行为包 + 资源包）
--------------------------
静态实例是世界的一部分：占格子、进距离场、挡光、有 AO。动态实例反过来，它每帧现算，不碰任何预
计算的表，所以怎么动都不用重建东西，位置也可以是小数。

一个动态实例 = 长相 + 动作，两样分开放，跟 Minecraft 的行为包/资源包是一个思路：

    scenes/你的场景/
      resource_pack/
        appearance.json     长相：用哪个模型、每格几刀、什么颜色
        models/ball.vox
      behavior_pack/
        behavior.json       动作：放哪、朝向哪、怎么走

appearance.json：

    {"looks": {
      "球":   {"model": "models/ball.vox", "k": 8,  "tint": [255, 200, 80]},
      "箱子": {"model": "models/box.vox",  "k": 16, "palette": {"1": [90, 140, 220, 255]}},
      "斜面": {"model": "models/ramp.vox", "k": 8,  "rots": [0, 90]}}}

    model     相对 appearance.json 自己所在的目录（包自带模型）；写 scene.json 里 models 的键也认
    k         每格切几刀，跟静态实例一个意思；不写就是模型最长边（正好塞满一格）
    tint      [r, g, b] 整体乘上去，0..255 和 0..1 都认
    palette   {"调色板索引": [r, g, b, a]} 改单个颜色，换皮肤用
    rots      这个 look 要烘哪几个朝向（只认 90 的整数倍），默认 0/90/180/270 全烘；
              任意角度（含 pitch/roll）的自由旋转用 0° 那份体素 + 每帧上传旋转矩阵，
              所以 rots 里必须留 0（默认就带）；只用一档就写 [0]，省三次烘焙

一个 look 占调色板一行：同一个 .vox 用 tint 或 palette 出好几套配色，体素只上传一次。

behavior.json：

    {"entities": {
      "滚球": {"look": "球",   "spawn": [64, 20, 64],
               "motion": {"type": "bob", "amp": 1.5, "speed": 0.4}},
      "守卫": {"look": "箱子", "spawn": [60, 15, 50], "facing": 90, "spin": 45}}}

    look      必须在资源包里存在，对不上在加载时就报错，不留到运行时
    spawn     初始位置，浮点格坐标，指的是包围盒原点
    facing    初始朝向：一个数 = 绕竖轴的角度（度），或 [yaw, pitch, roll] 三个欧拉角（度）
    motion    内置动作，见下
    spin      角速度（度每秒）：一个数 = 绕竖轴连续转，或 [wy, wp, wr] = 三个轴各自的角速度；
              连续角度，不走 90° 台阶

motion 只有四种：

    {"type": "static"}                              站着不动，只吃 spin
    {"type": "bob", "amp": 1.5, "speed": 0.4}       上下摆，amp 是格，speed 是 Hz，phase 是弧度
    {"type": "orbit", "center": [64, 18, 64],       绕 center 转圈，radius 是格，speed 是度每秒，
     "radius": 6, "speed": 60, "dy": 2.0}            dy 是可选的抬高，phase 是度

要更复杂的走位就自己写：引擎只负责把位置和朝向搬进实例表。

三档用法，从省事到全控：

    b = load_scene("scenes/你的场景"); eng = make_engine(ctx, b)
    for e in b["ENT"]: eng.spawn(e["name"])      # 行为包里写好的实体，进场景先造出来

    # 一档：全自动，按行为包动
    eng.spawn("滚球")                             # 也能直接给 look 名，绕过行为包
    eng.dyn_tick(dt); eng.render(...)             # 每帧 tick 一次，render 自己带上

    # 二档：位置自己算（写 AI、物理、寻路都靠这个）
    i = eng.spawn("守卫")
    eng.dyn_set(i, pos=[60.5, 16.0, 50.25], rot=180)

    # 三档：这一帧完全听我的，不要状态
    eng.render(..., dyn=[("球", 64.0, 20.5, 64.0, 0), ("箱子", 60, 15, 50, 90)])

规则，全部在加载/调用时检查完：

    - 最多 32 个，超了 spawn 直接报错（表一帧就 1.5 KB）
    - 动态实例整块不透明，模型内部不做半透明混合——半透明会让它反复命中自己
    - 它吃光照和雾：命中点所在格的天光和方块光照样乘上去，所以进洞会变暗、远处会被雾吃掉
    - 它不挡光、不投影、不进距离场和 16³ 粗盒，因为那些表是启动时算的
    - 它也不吃 AO：角点 AO 是预计算进贴图的，动态实例没有对应数据，边缘会比同形状的方块略平
    - dyn 表里名字写错、或者那个 look 没烘这个朝向，就当没有这个实例：少画一个，不整帧炸
    - 动态实例朝向任意：yaw 是 90 的整数倍且 pitch/roll 为 0 时走 Python 预烘体素；其余角度
      走自由旋转（世界包围盒按 |M|·半边长算，射线绕模型中心转进模型空间跑同一套局部 DDA，
      每帧每实例上传一个 3×3 矩阵）。静态实例仍然只收 90° 的整数倍

代价（480×300，Intel Arc 140T，配对交替测量，插了 finish 的纯 GPU 时间）：

    1 个      +2.6%
    3 个      +6.6%
    32 个     +19%（帧率 ×0.84）

每个实例多一次包围盒 slab 求交加一段最多 96 步的局部 DDA，而且只影响它自己盖住的那几列像素。
没有动态实例时这段分支根本不编进着色器（跟没有这个功能逐像素一致，实测 0 差异）。
自由旋转（45°）与预烘 0° 的开销相同：配对交替实测 45°/0° 时间比约 1.0（1、3、32 个实例都在
±3% 内），没有动态实例时新版与上一版编译出的着色器逐字节相同。


场景（数据，不是代码）
----------------------
一个场景就是一个目录，全程不需要碰 Python：

    scenes/demo/
      scene.json     世界来源、相机、太阳、开关
      blocks.json    方块表：id、名字、贴图、颜色、发光
      tex/*.png      贴图，尺寸随意，进来最近邻缩到 16×16
      world.npy      可选：世界本体（PNG 高度图或生成器也行）
      resource_pack/ 可选：动态体素的长相（appearance.json + models/*.vox）
      behavior_pack/ 可选：动态体素的动作（behavior.json）

scene.json：

    {"world":  {"gen": "hills", "base": 10, "amp": 5, "solid": 2, "surface": 3, "seed": 7},
     "camera": {"pos": [64, 26, 14], "yaw": 0.0, "pitch": 0.42},
     "sun":    {"dir": [0.4, -0.8, 0.3]},
     "render": {"fov": 72, "ao": true, "skip16": true, "sdf": true, "pyr": false, "mip": true, "view_dist": 80},
     "models": {"球": "models/ball.vox"},
     "instances": [{"model": "球", "pos": [64, 13, 64], "k": 16, "rot": 0}],
     "packs": {"appearance": "resource_pack/appearance.json",
               "behavior":   "behavior_pack/behavior.json"}}

render 里的开关：fov 视场角；ao 环境光遮蔽；skip16 / sdf / pyr 三个跳跃优化；mip 贴图 MIP 映射
（默认 true，写成 false 关闭 MIP，见「贴图 MIP 映射」）；view_dist 视距（1..1024，默认 80），
也可以不写字面量、用命令行 `--view-dist N` 覆盖。构造引擎时传 `view_dist=` 也可以；它不是每帧可改项，
要改重新建引擎。

models 和 instances 可以不写——不写就是纯方块世界，着色器里连实例分支都不编（见「模型实例」）。

packs 也可以不写：不写就按约定路径去找 resource_pack/appearance.json 和
behavior_pack/behavior.json，找不到当没有（见「动态体素」）。只有行为包没有资源包直接报错——
动作知道要动，但不知道长什么样。

world 有三种写法（尺寸由 `.npy` 数组形状或 `world.size` 指定，三轴各自 1..1024）：

    {"source": "world.npy"}                            uint8 / uint16 (X, Y, Z)，方块 id 0..2048，[x, y, z] 索引；
                                                       尺寸直接取数组形状（旧 uint8 文件自动升位）
    {"source": "height.png", "size": [X, Y, Z], ...}   灰度高度图；图片行是 z、列是 x；
                                                       "maxh": 20 映射灰度 0..255 到高度 0..maxh，
                                                       每列最上面那一格换成 "surface"（可选）
    {"gen": "flat" | "hills" | "caves", "size": [X, Y, Z], ...}
                                                       flat：top；hills：base、amp、seed；
                                                       caves：在 hills 上挖隧道（threshold）

世界三轴各自 1..1024，任意正整数都行，不要求是 16 的倍数。引擎内部把每轴向上补齐到 16 的倍数（补出来
的区域全是空气），逻辑边界按真实尺寸判断，所以补齐区域永远不会被画出来；旧场景不写尺寸就是
128×96×128。`.npy` 的数组形状决定尺寸，若再写一个对不上的 `world.size` 会直接报错；生成器和图片
在 `world.size` 省略时沿用旧的 128×96×128。超过 1024 的尺寸或视距在加载/构造时直接报错。

light 要么给 {"source": "light.npy"}（一个 (X, Y, Z, 2) 的天光/方块光数组），要么不写——
不写就自动算：头顶没有遮挡的格子天光是 15，再往侧面衰减；方块光从每个写了 "light" 的方块往外扩。

blocks.json：

    {"blocks": [
      {"id": 1, "name": "stone", "tex": "tex/stone.png"},
      {"id": 3, "name": "grass", "+y": "tex/grass_top.png", "-y": "tex/dirt.png",
                                 "+x": "tex/grass_side.png", "-x": "tex/grass_side.png",
                                 "+z": "tex/grass_side.png", "-z": "tex/grass_side.png"},
      {"id": 4, "name": "torch", "color": [255, 214, 120], "light": 14}]}

    +x / -x / +y / -y / +z / -z  六个面各自贴图（+X、-X、+Y 顶、-Y 底、+Z、-Z）
    tex                  六个面共用一张贴图
    top / side / bottom  旧的三面写法，仍兼容：+y 没写用 top，-y 没写用 bottom，
                         四个侧面没写用 side；然后退回 tex，最后退回 color
    color                [r, g, b]，没有贴图时用
    light                0..15 的发光等级
    size                 边长，浮点，默认 1；可以是 1.5，也可以是 [2, 1.5, 3]，见「方块大小」

缺文件不致命：没贴图就用调色板颜色，场景照样能出图。

大世界要留意资源代价：1024×1024×1024 的稠密世界，光 GPU 上的体素、方块归属、实例归属、天光、方块光
和距离场几张三维纹理就约 8.6 GB，另外还有 CPU 数组和构建时间，16 GB 显存/内存的机器可能分配失败。
按实际需要选尺寸，不要一上来就拉满。上限 1024 是 3D 纹理尺寸和实现的取舍，不是 int32 的极限。


贴图 MIP 映射
-------------
方块图集（blocks.json 的贴图）默认开启 MIP 映射，解决远处贴图闪烁/摩尔纹：

- Python 侧加载时用 numpy 生成 16→8→4→2→1 五级金字塔：每级 2×2 盒式下采样，RGB 按 alpha 加权
  平均（全透明像素的 RGB 不拉黑颜色），alpha 单独平均。
- 贴图是 RGBA8UI 整数纹理，不能走硬件 mipmap/过滤，所以五级全塞进同一张 2D 图集：每张 16×16
  小图是一个图块，图块号 = 原层 + lod × 基础层数（demo 是 30 个基础图块 → 150 个图块，图集 16 列
  256×256；130 个方块 ID / 780 个基础图块 → 3900 个图块，图集 64 列 1024×1024；2048 号方块 /
  12294 个基础图块 → 61470 个图块，图集 256 列 4096×4096）。
- 图集每行 cols 取不小于 sqrt(总图块数) 的最小 2 的幂，着色器用位运算把图块号换算成图块行列：
  `((L & (TEXCOLS-1))*16 + x, (L >> TEXSHIFT)*16 + y)`，再用 `texelFetch(usampler2D, ivec2, 0)`
  精确取 texel；没有滤波/环绕，图块之间不会渗色。`TEXCOLS/TEXSHIFT` 由引擎在编译前注入；图集边长
  超过 GL_MAX_TEXTURE_SIZE 时直接报错，不会悄悄画错。
- 着色器命中后自己算 LOD：像素世界宽度 = 命中距离 / fl，除入射角余弦换成表面步长，再除「该面
  世界边长 / 16」（自定义方块尺寸自动适用），取 u/v 两方向最大值，log2 得 0..4 级；用
  `texelFetch` 取两级图块并按小数位线性混合（三线性）。
- 只作用于方块贴图 u_tex；.vox 模型是按体素查调色板的纯色，不走这张贴图，自然不受影响。
  这项改动只换贴图的存放布局：旧场景贴图的每个 mip 图块逐字节不变，逐像素/深度回归 0 差异。
- 开关：scene.json 里 `"render": {"mip": false}`，或运行时 `eng.mip = 0`；关闭后贴图采样回到
  MIP 前的做法。LOD=0（像素覆盖不到 1 个纹素）的像素采样不变，只有远处会变。实测默认视角远景约 65% 像素改色、近处 0%，横向高频噪声约减半（3.78→1.81）；
  开销在噪声内（相对关 MIP 的耗时差 0~1%，4K 中位差 2% 但最小值几乎相同）。


加载层 API
----------
    build_macro(W3D)                 → MACRO，16³ 占用表；别手算
    load_atlas(base, blocks=None)    → TEXS、TEXA、S_FACE、发光 id、名字表
    load_sizes(base, blocks=None)    → {方块 id: (sx, sy, sz)} 浮点，只有 size≠1 的才在里面
    build_blocks(W3D, sizes=None)    → BID、BTAB（不给 sizes 就是 BID 全 0 + 一张 1×1 占位表）
    build_light(W3D, emissive=None)  → LIGHT、BLIGHT（模型实例也算遮挡，传 extra）
    load_vox(path)                   → .vox 的体素索引 + 256 色调色板
    build_instances(W3D, models, insts, base) → IID、MINS、MODELS、PAL
    load_appearance(path)            → look 列表（模型、k、tint、palette、rots）
    load_behavior(path, looks)       → 实体列表；look 对不上就报错
    load_world(spec, base=".")       → W3D
    load_scene(path)                 → 包：数组 + 相机 + 太阳 + 渲染开关（含算好的 fl）
    make_engine(ctx, bundle)         → 现成的 BoundLopeGL
    demo_scene()                     → 同样的包，纯内存生成，不需要文件


关键约定（改着色器之前先看这段）
--------------------------------
1. 每次迭代必须严格前进。跳跃没跨过格子边界就不算跳，立刻交回逐格步进，否则会在原地反复跳
   到步数上限，表现为成片漏画。
2. 各轴的下一格时刻 t1 一律从相机原点用同一个公式重算，不要累加。浮点微差会在掠射角上
   放大成一整条缝。
3. 跳完落地即判定：块掩码作废，不额外步进一格，用出口时刻减一格求入口面。
4. SDF 跳跃余量取 sd − 1.5：sd 是格心到最近实体格心的距离，射线可能在格内任意位置，要留出
   格子半径、半对角和 chamfer 误差。
5. 金字塔粗层存的是下界，还得减掉“当前点到格心”的距离才敢用。
6. 世界尺寸不再写死在着色器里：引擎按场景尺寸（`.npy` 形状或 `world.size`）在编译前生成
   `WX/WY/WZ`、粗盒/掩码维数 `GX/GY/GZ`、`MX/MY/MZ`，以及视距相关的 `FARFOG`、雾起点/斜率
   `FOG0/FOGK`、步数上限 `MAXIT`。三轴 1..1024，内部补齐到 16 的倍数；视距 1..1024，默认 80。
   默认 128×96×128、视距 80 生成的常量与旧版等价，输出和性能不变。渲染分辨率默认 480×300，
   可以构造时传 `rw=`/`rh=` 或命令行 `--res 宽 高` 覆盖，宽须整除 8、高须整除 4，不合法直接报错。
7. 方块贴图是 2D RGBA8UI 图集，不是纹理数组：五级 mip 图块按 16×16 方阵打包（每行 TEXCOLS 个，
   2 的幂），图块号 = 原层 + lod × 基础图块数 u_txn；采样一律 texelFetch 指定整数坐标，LOD 由
   着色器按像素张角×距离自算。不用纹理数组是为了绕开 Intel 的 2048 层上限。方块 ID 范围固定为
   0..2048（0=空气），W3D 用 uint16 / R16UI 存储并校验范围；2048 号区块需要 61470 个 mip 图块，
   图集为 256 列 4096×4096（64 MB），只受 2D 边长 GL_MAX_TEXTURE_SIZE 校验约束（本机 16384）。
   改图块尺寸（16）时 mip 级数、`16>>l0`、`16.0/(eu*cn)` 这些常数要一起改。

这几条都发生在对应平台的 `shader/*` 文件里；改完按 `F6`（或 `--watch`）热重载，并用
`python tools/check_shaders.py` 做编译检查。


性能
----

![四档分辨率实测画面（GIF 静态预览）](docs/assets/fps-demo-preview.png)

**20 秒实测帧率演示**：[看 GIF（约 6 MB）](docs/assets/fps-demo.gif)。

![20 秒实测帧率演示：480×300 → 1920×1080 → 2880×1800 → 3840×2160](docs/assets/fps-demo.gif)

四段各 5 秒——480×300 → 1920×1080 → 2880×1800 → 3840×2160；左下角是录制时用 `GL_TIME_ELAPSED` 实测的 GPU 帧率（会随视角和显卡时钟状态浮动），固定机位基准见下表。视频版只挂 B 站「编程王国」这一条：[《什么?!纯Python代码的体素渲染引擎，核显，竟跑出2000多帧!》](https://www.bilibili.com/video/BV1y3C2zYEmi/)。

可复现基准（仓库自带命令，不修改引擎）：

    python tools/bench.py
    python tools/bench.py --backend fragment --res 480x300 640x400   # 测 fragment 后端

v1.6.0 的 `tools/bench.py` 默认选中最新平台发布文件；Windows/Linux 的 compute 后端沿用下表同一路径，
数值与 v1.5.2 口径可比。`--backend fragment` 可在 Windows 上验证 GL 4.1 后端正确性，但**不代表 Apple M1
的帧率**，Mac 实测请用 `python tools/macOS-smoke.py`（或在那台机器上跑 bench）。

README 里的视觉资产全部由脚本生成，不需要手工重绘：
    python tools/bench.py --json docs/assets/benchmark.json        # 可选：更新性能数据（显卡冷却后测更准）
    python tools/make_readme_assets.py --version 1.6.0             # 重生成海报 + 三张 SVG + GIF/预览（约 1 分钟）
    python tools/make_readme_assets.py --version 1.6.0 --skip-gif  # 只重生成海报和 SVG（约 1 秒）
生成物：`docs/assets/performance-poster.png`、`docs/assets/fps-demo.gif`、`docs/assets/fps-demo-preview.png`、`docs/assets/diagrams/rabbit-jump-{hierarchy,layout,flow}.svg`。海报数据来自 `docs/assets/benchmark.json`、底图来自 `docs/assets/hero-frame.jpg`；SVG 模板在 `tools/svg_templates.py`；GIF 直接调用当前平台发布文件实时录制。

开发机 Intel Arc 140T 核显、`scenes/demo_big`、固定相机 `[64, 42, 8]` / yaw 0 / pitch 0.36、默认世界、视距 80、AO + skip16 + SDF + MIP 全开；每档分辨率单独建独立 GL 上下文，持续预热 3 秒后，用 `GL_TIME_ELAPSED` 包住 30 次 `render()` 为一组、测 5 组取中位（纯 GPU 帧时间）：

| 分辨率 | 像素数 | 中位帧时间 | FPS |
|---|---:|---:|---:|
| 480×300 | 144,000 | 0.461 ms | 2168.2 |
| 640×400 | 256,000 | 0.765 ms | 1307.0 |
| 1920×1080 | 2,073,600 | 5.238 ms | 190.9 |
| 2880×1800 | 5,184,000 | 12.110 ms | 82.6 |
| 3840×2160 | 8,294,400 | 19.478 ms | 51.3 |

口径：脚本默认按 **4K → 2.8K → 1080p → 640×400 → 480×300** 的顺序扫。低分辨率一帧太短，核显还没升到高频就测完了——先跑重负载把时钟拉满，480×300 才会落在 2000+ FPS 这一档；反过来先测 480×300 可能只得到约 700 FPS，这不是代码变慢，而是显卡电源状态不同（GIF 角标同理，随录制时的实时状态浮动）。不同机型/驱动请以自己跑出的 `tools/bench.py` 为准。

帧率随视角大幅波动，因为平均射线长度变了：看近处地面几格就命中，抬头时大量射线要一路走到 80 格雾界才放弃——空走的射线才是这个引擎的真实成本。

<details>
<summary>视角依赖、历史版本对比、实例与动态实例代价（展开）</summary>

开发机：Intel Arc 140T，480×300（144000 像素，4500 个 8×4 tile，由 256 个持久工作组循环领取）。

    视角              帧率
    低头看地面        约 2600
    抬头看天          约 1400
    平视远山          约 800 ~ 900
    略微俯视          约 1100

帧率随视角大幅波动，是因为平均射线长度变了：看近处地面几格就命中，抬头时大量射线要一路
走到 80 格雾界才放弃——空走的射线才是这个引擎的真实成本。

三个跳跃开关都是纯优化，输出必须完全一致，关掉任何一个只影响速度：
    skip16   仰视和长空气路径收益最大，密林平视只差几个百分点；它抬的是下限
    sdf      对纯方块世界是负收益（约 −5%），默认打开只为以后能画任意形状
    pyr      在距离场之上再省一点，同样很小，默认关

SDF 这类跳跃在纯体素场景里几乎不赚，因为方块几何本身是硬的、格子对齐的；它的价值在于同一套
求交代码以后能吃任意形状（非体素场景、UI 面板），代价是多维护一层距离场。

调度与 MIP 的实测（v1.3.0，demo_big，同轮交替测中位，纯 GPU 时间）：

    v1.2.1 → v1.3.0（持久工作组 + MIP 开）
    480×300     0.468 → 0.480 ms（−2.5%）
    1920×1080   5.350 → 5.303 ms（+0.9%）
    2880×1800  12.576 → 12.167 ms（+3.4%）
    3840×2160  19.687 → 19.872 ms（−0.9%，噪声内）

持久工作组本身高分辨率约 +3~5%；MIP 开/关的差在 0~1%（4K 中位差 2% 但最小值几乎相同，判噪声）；
480×300 因为 per-tile 同步/原子开销反而略慢约 1~2%。探索过的逐 lane 光线压缩（持久光线槽 +
组内队列）在 Intel Arc 的 SIMT 上因 INIT 散列化慢 25% 以上，按止损线未合入。

v1.5.0 默认世界 + 默认视距 80 的回归性能（demo_big，无实例，配对交替测中位，纯 GPU 时间）：

    分辨率          v1.4.0                  v1.5.0                  变化
    480×300        0.4929 ms (2028.6 fps)  0.4908 ms (2037.4 fps)  +0.4%（噪声）
    1920×1080      5.771 ms (173.3 fps)    5.794 ms (172.6 fps)    -0.4%（噪声）
    2880×1800      13.088 ms (76.4 fps)    12.854 ms (77.8 fps)    +1.8%（噪声）

也就是默认参数下帧率和上一版持平；世界尺寸/视距参数化没有给旧场景增加开销。自定义视距的代价只
落在空走射线上（demo_big，480×300，同视角）：视距 80 约 2243 fps、160 约 1568 fps、320 约 1099
fps、1024 约 414 fps；天空占比越高、视距越长，下降越明显。这是预期行为，默认 80 不受影响。

v1.5.1 全 2D 图集回归性能（demo_big，无实例，默认世界/默认视距；与 v1.5.0 纹理数组逐帧配对交替
测中位帧时间比，抵消机器后台负载）：

    分辨率         新/旧帧时间比      变化
    480×300        0.9984            -0.16%（约 0.485 ms / 2060 fps）
    1920×1080      1.0064            +0.64%
    2880×1800      1.0002            +0.02%

三项都在噪声内，没有可测性能下降；2D 图集的额外成本只有每个命中像素几次整数位运算/地址计算。

v1.5.2 方块 ID 上限 2048（W3D 从 uint8 宽到 uint16 / R16UI）回归性能（demo_big，无实例，默认
世界/默认视距；与 v1.5.1 逐帧配对交替测中位帧时间比）：

    分辨率         新/旧帧时间比      变化
    480×300        0.9982            -0.18%
    1920×1080      0.9997            -0.03%
    2880×1800      0.9987            -0.13%

三项均在噪声内，没有可测性能下降；只有 W3D 3D 纹理从每格 1 字节变为 2 字节，采样指令数不变。

模型实例的代价（配对交替测量，插了 finish 的纯 GPU 时间，同位相机）：

    世界里没有实例                      −0.4%，在噪声里（实例分支根本没编进着色器）
    一整面铺满视线的模型墙 vs 方块墙      +20% 时间 → 帧率 ×0.83
    远处零星几个实例                    量不出来

也就是说：只要不是把整屏都塞成模型几何，这个功能基本是白送的。

动态实例的代价（同一个测法）：

    1 个      +2.6%
    3 个      +6.6%
    32 个     +19%（帧率 ×0.84）

它跟静态实例是两条路：静态实例在世界网格里，代价落在“射线走过它那几格”上；动态实例是每像素先
扫一遍实例表，代价落在“多少个实例挡在你前面”上。32 个是上限，也是一帧最坏情况。

</details>


局限
----
- 地形只有轴对齐方块：方块尺寸可以是任意浮点，但方向永远轴对齐；想要别的形状就上 .vox 实例。
  动态实例能任意轴旋转（yaw/pitch/roll），静态实例的朝向只到 90° 的整数倍；两者都不能非均匀
  缩放、不能在模型内部做半透明混合
- 没有 CSG：两块几何相交就是相交，不做布尔运算，实例之间连重叠都不许
- 世界三轴各自 1..1024，视距 1..1024（默认 80）；不做流式分块，1024³ 满世界很吃显存/内存；渲染分辨率默认 480×300，可用 `--res 宽 高` 或构造参数 `rw=`/`rh=` 改（compute 后端宽整除 8、高整除 4；fragment 后端任意正整数）
- macOS fragment 后端首版只支持静态世界核心：静态模型实例（IID）和动态实例/动态体素（DYNV/ENT）会明确报错，`--stat` 会自动关闭并提示；需要这些功能请在 Windows/Linux compute 后端运行
- 发布包必须和 `shader/` 保持同级目录结构；不是裸 `.py` 单文件
- 没有视锥/tile 剔除，每帧全屏像素全量重算
- 透明面靠 alpha 累积，能叠的层数有限，累积到 0.95 就收束
- 只有硬阴影（面朝向 × 光照值 × AO），没有软阴影
- 动态实例最多 32 个，整块不透明，不吃 AO、不挡光不投影；内置动作只有站着、上下摆、绕圈、
  自转四种，自转是连续的（绕竖轴或任意轴角速度），要别的走位得自己算位置然后 dyn_set
- 动态体素不会跟着世界一起进几何加速结构，所以它可以穿过方块，碰撞、寻路这些得自己写


路线图
------
- 平滑光照：天光传播的平滑版本，替换现在的逐格光照
- RT：主命中之外的反射与阴影，软阴影挂在它下面
- TAA：时域抗锯齿
- macOS fragment 后端补齐静态实例与动态实例（GL 4.1 下的纹理/分支方案）
- 三者都做成独立开关的插件，引擎本体不塞条件分支


常见疑问
--------
问：任务管理器里 GPU 的 "Compute" 一直是 0%，负载全在 "3D"，是没走计算着色器吗？
答：那些计数器来自 Direct3D 的引擎统计，多数驱动上 OpenGL 的计算队列不计入那一栏，被并进 3D。
判断有没有真走 compute，看帧率变化，或者关掉 dispatch 对比画面，别信那个百分比。

问：标题栏那几千帧是真的吗？
答：以前不是——那时候每帧要把画面读回 CPU、交给 pygame 放大再贴屏，那个数字测的是这条 CPU 链路。
现在窗口本身就是 GL 上下文，算完的纹理直接贴屏，不回读、不经过 CPU，所以标题栏就是真实出帧速度
（开发机上 960×600 大约 500–1000 fps，波动取决于窗口有没有被遮挡）。想看纯 GPU 时间，插 finish
强制同步再测。


许可
----
GNU General Public License 第 3 版（GPLv3）。

你可以使用、学习、修改、再分发这个引擎，包括商用，条件是：你分发的东西里只要含有它，整个作品
也必须以 GPL 发布并公开源码。想把它塞进闭源产品里卖，需要另外向作者取得商业授权。

版权所有 (C) 2026 ProgrammingCreative