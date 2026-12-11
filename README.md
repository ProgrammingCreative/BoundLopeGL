BoundLopeGL
===========
一个纯计算着色器的体素光线追踪渲染引擎。

整屏像素一次 dispatch：一个线程 = 一个像素 = 一条射线。CPU 每帧只做三件事——设几个 uniform、
发一次 dispatch、把结果纹理拿走。没有顶点缓冲，没有三角形，没有光栅化。

名字里的 Bound 是包围盒（bounding box），也是兔子的蹦——射线不逐格爬，是一级一级跳过去的。


特性
----
- 三级跳跃：16³ 粗盒 → 4³ 块位掩码 → 1³ 逐格精算
- 4³ 掩码打成 64 位整数，整张表 192 KB 常驻 L2；每个工作组把附近 4×4×4 窗口预载进共享内存
- 两种可选的安全跳跃：SDF 距离场（chamfer 1/√2/√3 两遍扫描）、4 格/16 格距离场金字塔
- 逐像素：面法线光照 + 天光/方块光双通道（各 0..15）+ 角点插值 AO + 贴图集采样
- 透明面按距离累加 alpha，累积不透明度到 0.95 提前收束
- 输出一张 RGBA8 纹理：RGB 是颜色，A 是命中距离 / FARFOG，雾深白送
- 最多 32 个带朝向、带面部贴图的可动 SDF 盒，走同一条射线求交
- 场景是数据不是代码：一个场景目录（json + PNG）就够，不用改 Python
- 自定义方块大小：一格可以属于一个更大的方块（整数倍、按倍数对齐），贴图铺满整个块面而不是
  逐格重复


目录结构
--------
GPU_CS        计算着色器全文（三级跳、SDF/金字塔、AO、图集、雾、混合、统计计数器）
_pack_m4      体素表 → 4³ 块位掩码（bit = lx + 4*ly + 16*lz）
_sdf_sweep    chamfer 1/√2/√3 两遍扫描，到最近实体的距离（只低估，不高估）
_sdf_full     全图重算距离场
_sdf_patch    改一格只重算半径 16 的窗口、写回半径 8，结果等价于全图重算
_pyr_down     距离场降一层
_pyr_build    建 4 格层和 16 格层
_pyr_tex      距离场 → R8UI 纹理（必须整数格式，R8_UNORM 会被插值毁掉）
BoundLopeGL   渲染器类：sync 世界 / render 一帧 / read 取回像素 / release 释放

数据层（在引擎下面，引擎本身从不读文件）

build_macro(W3D)                 体素表 → 16³ 粗盒占用表，省得有人手算
load_atlas(base, blocks=None)    blocks.json + PNG → TEXS、TEXA、S_FACE、发光 id、名字表
load_sizes(base, blocks=None)    blocks.json 里的 size → {方块 id: 边长}
build_bsize(W3D, sizes=None)     {id: 边长} → 每格一个边长字节（见「方块大小」一节）
build_light(W3D, emissive=None)  天光与方块光，各 0..15
load_world(spec, base=".")       .npy / PNG 高度图 / 生成器 → W3D
load_scene(path)                 场景目录 → 一个包：数组 + 相机 + 太阳 + 开关
make_engine(ctx, bundle)         包 → 现成的渲染器（顺手把数组变成 C 连续）
demo_scene()                     同样的包，纯内存生成，不需要任何文件

运行入口（`python BoundLopeGL.py` 背后就是它）

main(argv=None)                  场景目录、窗口尺寸、键盘相机、每帧渲一次


运行环境
--------
- 一块 OpenGL 4.3 以上的显卡（要 compute shader 和 image load/store）。开发机是 Intel Arc
  140T，AMD、NVIDIA、Intel 都能跑
- Python 3.10 以上
- 依赖包：moderngl 5.x、numpy、numba、pillow、pygame-ce

pygame-ce 只为开窗口。引擎本身从来不往窗口画（它渲进一张纹理），但仓库自带的那段运行入口
要用它，所以直接把仓库拉下来跑就得装。


跑起来
------
这是一个 clone 下来直接运行的仓库，不是一个装完再 import 的包。它不在 PyPI 上，也没有一个
名叫 BoundLopeGL 的模块供你 import：引擎就是一个文件，运行这个文件就会开一个窗口。

    git clone <仓库地址> BoundLopeGL
    cd BoundLopeGL

    python -m venv .venv
    .venv\Scripts\activate            # Windows
    source .venv/bin/activate         # macOS / Linux

    pip install -r requirements.txt
    python BoundLopeGL.py scenes/demo

窗口起来以后：

    W A S D        贴地前后左右移动
    空格 / Shift    上升 / 下降
    方向键          转头
    Esc             退出

帧率实时显示在标题栏上。启动比帧率看起来的慢：第一帧之前距离场要在 CPU 上建一遍（有 numba
是几秒，没有大概一分钟），之后每一帧都是 GPU 在干活。

换任意场景目录都行，窗口尺寸可选：

    python BoundLopeGL.py scenes/demo_big
    python BoundLopeGL.py scenes/demo 1280 800

引擎固定渲 480×300，窗口只是把它放大，所以窗口开大不花钱。


不用数据层，直接开一帧
----------------------
数据层存在的意义是让场景成为数据而不是代码。如果你改的是引擎本身，可以完全绕开它，自己把数组
喂给构造函数——运行入口内部就是这么写的：

    import moderngl
    from BoundLopeGL import BoundLopeGL

    ctx = moderngl.create_standalone_context(require=430)
    eng = BoundLopeGL(ctx, W3D, LIGHT, BLIGHT, MACRO, TEXS, TEXA, S_FACE)

    eng.render(cam=(64.0, 30.0, 64.0), yaw=0.0, pitch=1.2,
               OX=0, OZ=0, LD=(0.4, -0.8, 0.3),
               sheep=[], ao=True, skip=True, fl=330.0)

    rgb = eng.read()      # (480, 300, 3) uint8，行 0 是画面底部
    dep = eng.dep         # (480, 300) float32，每像素命中距离

世界改了以后调一次 eng.sync(W3D, LIGHT, BLIGHT, MACRO, BSIZE)：掩码和距离场一起更新（距离场只
重算改动点附近的窗口）。构造函数已经 sync 过一次，所以第一次 render 就有画面。BSIZE 不传就
维持原来的块边界。


接口
----
BoundLopeGL(ctx, W3D, LIGHT, BLIGHT, MACRO, TEXS, TEXA, S_FACE,
            sdf=True, pyr=False, skip16=True, stat=False, BSIZE=None)

    ctx      已建好的 moderngl 上下文，要 require=430
    sdf      C 分支：距离场跳跃，默认开
    pyr      D 分支：金字塔跳跃，默认关（依赖 sdf）
    skip16   A 分支：16³ 粗盒跳跃，默认开
    stat     统计计数器（每像素一次原子加，很慢，只用来量数据）
    BSIZE    uint8 (128,96,128)，每格所属方块的边长，由 build_bsize 生成；None 就是全 1

sync(W3D, LIGHT, BLIGHT, MACRO, BSIZE=None)
    世界真变了才调。重传三张体素纹理、重建 4³ 掩码；距离场走增量补丁，改动太多就全图重算。
    方块大小也变了就把 BSIZE 一起传进来，不然还是老的边长。

render(cam, yaw, pitch, OX, OZ, LD, sheep, ao, skip, fl)
    cam     相机位置，浮点格坐标
    yaw     偏航，弧度
    pitch   俯仰，弧度；正值向下（fw.y = -sin(pitch)）
    OX, OZ  世界原点偏移，窗口跟着玩家走时用
    LD      平行光方向，单位向量，指向光源
    sheep   可动 SDF 盒列表 [(x, y, z, yaw), ...]，最多 32 个；空列表就是没有
    ao      环境光遮蔽开关
    skip    16³ 粗盒跳跃开关
    fl      焦距（像素），FL = (RW/2) / tan(FOV/2)

read()
    读回一帧，返回 (480, 300, 3) uint8。注意 GL 原点在左下，行 0 是画面底部，要翻自己翻。
    距离靠 alpha 解码：dep = alpha × 80 / 255。

release()
    释放引擎持有的全部 GL 对象。上下文归调用方管。


数据格式
--------
体素数组都是 [x, y, z] 顺序的 numpy 数组（上传成 texture3d 后内部按 (z, y, x) 采样）。

    W3D      uint8  (128, 96, 128)   方块 id，0 = 空气
    LIGHT    uint8  (128, 96, 128)   天光 0..15
    BLIGHT   uint8  (128, 96, 128)   方块光 0..15
    MACRO    int32  (8, 6, 8)        16³ 粗盒占用，0 = 空，非 0 = 盒里有东西
    TEXS     uint8  (N, 16, 16, 3)   贴图集，一格 16×16
    TEXA     uint8  (N, 16, 16)      对应 alpha
    S_FACE   uint8  (16, 16, 3)      单张面部贴图，取中心像素给可动盒的头上色
    BSIZE    uint8  (128, 96, 128)   这一格所属方块的边长，1..32

每个方块占连续 3 层：层号 = id * 3 + face，面的顺序按着色器真正采样的来——
0 = 底面、1 = 侧面、2 = 顶面。朝上的面取样的是第 2 层（着色器里 tface == 2），
所以把顶面贴图放到第 0 层，地面上铺的就全是底面贴图。TEXS 至少要 (最大 id + 1) * 3 层。


方块大小
--------
方块可以比一格大。大小写在 blocks.json 的 "size" 里（默认 1），由 build_bsize 落实成
每格一个边长。合并按两条规矩来：

    - 只有整个 K³ 区域都是同一个 id 才合并；
    - 块的角对齐到 K 的倍数，所以着色器只凭「格坐标 + 边长」就能反推原点：i - i%K。
      这也是 GPU 上不用存一张原点表的原因。

用之前要知道的三件事：

    - K 得能整除那个轴的世界尺寸才会一直用到边上，剩下的条带按 1 画，不会报错也不会画歪；
    - 边长 K 的方块需要 K 格同种材料的厚度，一格厚的草皮永远合不成 2×，所以「草皮盖土」
      的地形就是 1× 的草 + 合并过的土。想要看得见大块，就把地表本身做厚、并把 size 给它；
    - 几何不变：两种情况下实心的格子完全一样，变的只有贴图比例（一整张图铺满整块面，而不是
      每格重复一次）。AO、光照、命中距离一律还是按格算，和全 1 尺寸完全相同——按整块面插值的
      版本试过并撤掉了，因为一个被挡住的角会摊到四分之一块面上，看着就是一块黑斑。


场景（数据，不是代码）
----------------------
一个场景就是一个目录，全程不需要碰 Python：

    scenes/demo/
      scene.json     世界来源、相机、太阳、开关
      blocks.json    方块表：id、名字、贴图、颜色、发光
      tex/*.png      贴图，尺寸随意，进来最近邻缩到 16×16
      world.npy      可选：世界本体（PNG 高度图或生成器也行）

scene.json：

    {"world":  {"gen": "hills", "base": 10, "amp": 5, "solid": 2, "surface": 3, "seed": 7},
     "camera": {"pos": [64, 26, 14], "yaw": 0.0, "pitch": 0.42},
     "sun":    {"dir": [0.4, -0.8, 0.3]},
     "render": {"fov": 72, "ao": true, "skip16": true, "sdf": true, "pyr": false}}

world 有三种写法：

    {"source": "world.npy"}                            uint8 (128, 96, 128)，[x, y, z] 索引
    {"source": "height.png", "maxh": 20, "surface": 3} 灰度高度图；图片行是 z、列是 x；
                                                       灰度 0..255 映射到高度 0..maxh，
                                                       每列最上面那一格换成 surface
    {"gen": "flat" | "hills" | "caves", ...}           flat：top；hills：base、amp、seed；
                                                       caves：在 hills 上挖隧道（threshold）

light 要么给 {"source": "light.npy"}（一个 (X, Y, Z, 2) 的天光/方块光数组），要么不写——
不写就自动算：头顶没有遮挡的格子天光是 15，再往侧面衰减；方块光从每个写了 "light" 的方块往外扩。

blocks.json：

    {"blocks": [
      {"id": 1, "name": "stone", "tex": "tex/stone.png"},
      {"id": 3, "name": "grass", "top": "tex/grass_top.png",
                                 "side": "tex/grass_side.png", "bottom": "tex/dirt.png"},
      {"id": 4, "name": "torch", "color": [255, 214, 120], "light": 14}]}

    tex                  三个面共用一张贴图
    top / side / bottom  分面贴图；哪面没给就退回 tex，再退回 color
    color                [r, g, b]，没有贴图时用
    light                0..15 的发光等级
    size                 边长（格），1..32，默认 1，见「方块大小」

缺文件不致命：没贴图就用调色板颜色，场景照样能出图。

尺寸必须和着色器的 const 对上。对不上时 load_world 直接报错，给出实际形状和要改的两处
（本文件的 WX/WY/WZ，着色器里那行 const int RW,RH,WX,WY,WZ）。不做静默裁剪或补边。


加载层 API
----------
    build_macro(W3D)                 → MACRO，16³ 占用表；别手算
    load_atlas(base, blocks=None)    → TEXS、TEXA、S_FACE、发光 id、名字表
    load_sizes(base, blocks=None)    → {方块 id: 边长}，只有 size > 1 的才在里面
    build_bsize(W3D, sizes=None)     → BSIZE，每格一个边长（不给 sizes 就是全 1）
    build_light(W3D, emissive=None)  → LIGHT、BLIGHT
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
6. 世界尺寸和分辨率是着色器里的 const，改尺寸必须两边一起改；构造时会校验，不匹配直接报错。


性能
----
开发机：Intel Arc 140T，480×300（115200 像素，3600 个 8×4 工作组）。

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


局限
----
- 只画轴对齐整数方块：没有 CSG、没有任意几何、没有骨骼动画
- 世界尺寸固定 128×96×128，分辨率固定 480×300，都是着色器 const
- 没有视锥/tile 剔除，每帧全屏像素全量重算
- 透明面靠 alpha 累积，能叠的层数有限，累积到 0.95 就收束
- 只有硬阴影（面朝向 × 光照值 × AO），没有软阴影


路线图
------
- 平滑光照：天光传播的平滑版本，替换现在的逐格光照
- RT：主命中之外的反射与阴影，软阴影挂在它下面
- TAA：时域抗锯齿
- 三者都做成独立开关的插件，引擎本体不塞条件分支


常见疑问
--------
问：任务管理器里 GPU 的 "Compute" 一直是 0%，负载全在 "3D"，是没走计算着色器吗？
答：那些计数器来自 Direct3D 的引擎统计，多数驱动上 OpenGL 的计算队列不计入那一栏，被并进 3D。
判断有没有真走 compute，看帧率变化，或者关掉 dispatch 对比画面，别信那个百分比。

问：2600 帧是真的吗？
答：那是 CPU 侧帧循环的计数。480×300 下发一次 dispatch 的开销已经和 GPU 同量级，这个数字更多
说明“没被 GPU 卡住”。想看纯 GPU 时间得插 finish 强制同步再测。


许可
----
GNU General Public License 第 3 版（GPLv3）。

你可以使用、学习、修改、再分发这个引擎，包括商用，条件是：你分发的东西里只要含有它，整个作品
也必须以 GPL 发布并公开源码。想把它塞进闭源产品里卖，需要另外向作者取得商业授权。

版权所有 (C) 2026 ProgrammingCreative
