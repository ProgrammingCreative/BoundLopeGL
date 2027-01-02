# 兔跳算法：让体素光线追踪一次跳 16 格

> BoundLopeGL 技术拆解 · 算法/基准对应 v1.5.2，v1.6.0 已改为平台化外部着色器；主着色器见 `shader/boundlope-compute-Windows-Linux.glsl`

BoundLopeGL 是一个完全跑在 GLSL 4.3 compute shader 里的体素光线追踪引擎：没有顶点缓冲、没有三角形、没有光栅化，一个线程 = 一个像素 = 一条射线。

这篇文章只拆它最核心的加速结构：**三级兔跳**（16³ 粗盒 → 4³ 位掩码 → 1³ 精确格）。读完你应该能：

1. 在纸上画出三级结构和 64-bit 掩码的位布局；
2. 自己写一个简化版的 three-level DDA；
3. 明白为什么“跳到边界”比“每格加一”快，又为什么整数落点不能省；
4. 用仓库自带的 `tools/bench.py` 复现同样的数据，并对结果做正确性自检。

---

## 0. 先看结论

默认世界是 128 × 96 × 128 个 1³ 格，共 **2,097,152 格**。如果一条射线逐格走，最多要检查 80 格才到雾界（`FARFOG = 80`）。兔跳把它拆成三级：

- **A：16³ 粗盒**。每盒 1 个 `int`，0 表示整盒空气，一步跳过 4,096 个格；
- **B：4³ 块**。每块 1 个 64-bit 位掩码，0 表示这 64 个格全空，一步跳过 64 个格（省 3 次逐格）；
- **C：1³ 精确格**。只有位掩码说“这一格可能有东西”时，才继续到逐格 DDA、读方块 ID 和着色。

再加两个可选的保守跳：SDF 距离场（默认开，为以后支持任意形状留路）和 4/16 格距离场金字塔（默认关）。它们不是主路径，本文重点讲 A/B/C 这三级。

![三级兔跳结构：16³ 粗盒 → 4³ 块位掩码 → 1³ 精确格](assets/diagrams/rabbit-jump-hierarchy.svg)

*图 1：三级结构。默认世界 384 个粗盒、24,576 个 4³ 块、2,097,152 个 1³ 格。*

---

## 1. 为什么不是八叉树，而是固定三级？

传统体素加速结构常用八叉树或稀疏体素层级：每个节点存 8 个子节点，射线在一棵树里往下钻。树的查询要维护节点栈、处理不等深的分支，对 GPU 的 SIMT 线程组不友好——同一 warp 里的 32 条射线一旦走进不同形状的树，分支发散会很快吃掉收益。

BoundLopeGL 选择了另一条路：**固定三级、位测试优先、每级只存“有没有实体”**。

- 第一级 16³ 粗盒：`u_macro` 纹理每盒 1 个 `int`，读一次就能判断“整盒有没有东西”；
- 第二级 4³ 块：64 个格压缩进一个 `uvec2`（64 bit），一次位运算就能判断“这一格所在的 64 格块有没有东西”；
- 第三级 1³ 格：只有第二级给“有”才读 `u_w3d`（`R16UI`，每格 16 位方块 ID，0 = 空气）。

这三级的尺寸不是拍脑袋：16³ 盒里正好放 4×4×4 = 64 个 4³ 块；每个 4³ 块里正好 4³ = 64 个 1³ 格；64 格又刚好塞进一个 64-bit 整数。所有除法都是 `>>4`、`>>2`、`&15`、`&3`，没有浮点、没有查表寻址的乘法链。

默认世界下的硬数字：

| 层级 | 尺寸 | 数量（默认世界） | 每项大小 | 合计 |
|---|---:|---:|---:|---:|
| 1³ 格 | 1³ | 128 × 96 × 128 = 2,097,152 | 2 B（u16） | 约 4 MB |
| 4³ 块 | 4³ 格 | 32 × 24 × 32 = 24,576 | 8 B（`uvec2`） | **192 KB** |
| 16³ 粗盒 | 16³ 格 | 8 × 6 × 8 = 384 | 4 B（`int`） | 1.5 KB |

最关键的数是第二行：**整张块掩码表只有 192 KB**。这意味着它在主流 GPU 的 L2 里能整张放得下，不会像稀疏树那样把缓存打得七零八落。

---

## 2. 数据布局：64 个格怎么塞进一个 `uvec2`

### 2.1 块掩码表 `m4`

掩码表定义在着色器顶部的 SSBO 里：

```glsl
layout(std430,binding=1) buffer Mac4Buf{uvec2 m4[];};
```

块坐标 `(qx, qy, qz)` 到数组下标的映射是：

```glsl
int idx = ((qx * MY + qy) * MZ + qz);   // MX=32, MY=24, MZ=32
uvec2 cm4 = m4[idx];
```

`m4` 是 `uvec2`，两个 32 位分量共 64 位。块内格坐标 `(lx, ly, lz)` 都是 0..3，位下标定义为：

```glsl
int qb = (qx & 3) + 4 * (qy & 3) + 16 * (qz & 3);
```

注意这个顺序是 `lx + 4*ly + 16*lz`，不是按 x 先铺满的直觉顺序。由此可得：

- `qb = 0..15`（`lz = 0`）→ `cm4.x` 的 bit 0..15；
- `qb = 16..31`（`lz = 1`）→ `cm4.x` 的 bit 16..31；
- `qb = 32..47`（`lz = 2`）→ `cm4.y` 的 bit 0..15；
- `qb = 48..63`（`lz = 3`）→ `cm4.y` 的 bit 16..31。

所以一次位测试写成：

```glsl
int qb = (qx & 3) + 4 * (qy & 3) + 16 * (qz & 3);
if ((((qb < 32) ? cm4.x : cm4.y) >> uint(qb & 31) & 1u) == 0u)
    continue;                      // 这 1³ 格是空气，直接下一轮
```

如果 bit 是 1，才轮到 `texelFetch(u_w3d, ...)` 读 16 位方块 ID。这个顺序很重要：**大多数空气格在掩码这一关就被拦掉了，根本不碰 3D 方块纹理**。

![192 KB 块掩码表、64-bit 位布局与工作组 LDS 窗口](assets/diagrams/rabbit-jump-layout.svg)

*图 2：`m4` 的线性下标、一个 `uvec2` 的 64 位分配，以及每个工作组把 64 个块掩码搬进 LDS 的窗口。*

### 2.2 为什么要小心窗口偏移

引擎支持只更新/只渲染世界的一个窗口（`OX`、`OZ` 偏移）。因此世界坐标和数组下标之间还有一个 `u_off` 换算：

```glsl
int qx = ix - u_off.x;   // x 方向
int qy = iy;             // y 方向没有窗口偏移
int qz = iz - u_off.y;   // z 方向
```

这个偏移在 2D 图集和实例包围盒上踩过坑（见 v1.3.2 的修复），在掩码/粗盒跳跃里同样要统一：所有 `>>4`、`>>2`、`&3` 都应该作用在**世界偏移后的局部坐标**上，而不是原始世界坐标。否则 `OX/OZ ≠ 0` 时掩码和几何会整体错位。

### 2.3 16³ 粗盒的 `u_macro`

粗盒层更简单：`u_macro` 是 3D 种子纹理，每盒一个 `int`。查询函数 `ray_box()` 返回 `true` 表示“空”（变量名叫 `e16`，容易和“实体”混淆）：

```glsl
bool ray_box(int ix, int iy, int iz) {
    int gx = (ix - u_off.x) >> 4;
    int gy = iy >> 4;
    int gz = (iz - u_off.y) >> 4;
    if (gx < 0 || gx >= GX || gy < 0 || gy >= GY || gz < 0 || gz >= GZ) return true;
    return texelFetch(u_macro, ivec3(gz, gy, gx), 0).r == 0;
}
```

为什么粗盒能省？因为一条射线经常穿过大片空气。只要当前格落的粗盒是空的，A 分支就会一口气跳到这个 16³ 盒的出口边界，完全跳过盒内 4³ 块的检查。

---

## 3. 主循环：三套边界时刻

理解兔跳，关键是理解三套“下一次跨边界发生在什么时候”的变量：

| 变量 | 含义 | 轴的推进量 |
|---|---|---|
| `t1x, t1y, t1z` | 到下一格边界的射线参数 `t` | 1 格 |
| `t4x, t4y, t4z` | 到下一 4³ 块边界的 `t` | 4 格 |
| `t16x, t16y, t16z` | 到下一 16³ 粗盒边界的 `t` | 16 格 |

其中 `tdx = abs(1.0 / d.x)`，所以跨过一个轴上的距离 `Δx` 所需参数增量是 `|Δx| * tdx`。初始化时三套值都从相机原点 `O = (x0, y0, z0)` 用同一个公式算：

```glsl
t1x  = abs(float(ix + bx1) - x0) * tdx;   // ix 为当前格坐标
t4x  = abs(float(u_off.x + ((g4x + bx1) << 2)) - x0) * tdx;
t16x = abs(float(u_off.x + ((g16x + bx1) << 4)) - x0) * tdx;
```

`bx1` 是方向偏置：`d.x > 0` 时取 1，否则取 0。`y/z` 轴同理。

主循环（`for(int it=0; it<MAXIT; it++)`，`MAXIT = 128`）每一轮按顺序做四件事：

1. 如果 `u_skip != 0` 且当前粗盒为空（`e16` 为真）→ **A 跳**；
2. 否则如果当前 4³ 块掩码全 0 → **B 跳**；
3. 否则如果开了 SDF / 金字塔，尝试一次保守跳；跳不了就执行**精确 1³ DDA**；
4. 落地后检查当前格掩码 bit 和方块 ID；空气就 `continue` 进入下一轮。

![trace 主循环流程：A 粗盒跳、B 块跳、C 可选保守跳、D 精确 DDA、落地判定](assets/diagrams/rabbit-jump-flow.svg)

*图 3：主循环流程。B 跳是基础路径的一部分，不受 `u_skip` 开关控制；`u_skip` 控制的是 A 跳。*

### 3.1 A 分支：16³ 粗盒跳

只有当 `u_skip != 0 && e16` 时进入。先找三个轴里最早的粗盒出口时刻：

```glsl
float tj = min(t16x, min(t16y, t16z));
if (tj > FARFOG) break;                 // 已经超出雾界，不用再跳
vec3 p = vec3(x0, y0, z0) + tj * d;     // 落点
```

然后根据哪个轴的 `t16` 最小，决定射线穿过的是哪个面、落到哪个相邻的粗盒里。最后重算 `t1 / t4 / t16` 和 `e16`，把 `cg4` 置为 -1 让块掩码缓存失效。下一轮要么直接在空中继续跳，要么落到实体盒里交给 B/C 处理。

**这里有一个非常重要、也非常隐蔽的精度坑**，v1.3.1 修过：

旧实现用“边界坐标减 `1e-4` 再 floor”来找负方向落点：

```glsl
bx = float(u_off.x + (jx << 4) + 16 - 1e-4);
ix = int(floor(bx));
```

当世界坐标绝对值到 2048 时，float32 的 ULP（相邻可表示浮点数间距）是 `2^-12 ≈ 2.44e-4`。`16 - 1e-4` 在浮点加法里直接被舍入回整数边界。于是 `floor(bx)` 落回旧 16³ 盒自己的边界格，重算 `t16` 变成 `tj + 0`，下一轮还是同一个盒、同一个落点——射线原地自跳，直到 128 步耗尽被当成天空色。表现为稀疏的单像素“雪花”、成片天空色矩形，以及同一批像素反复采样导致帧率下降。

修复思路不是继续调 epsilon，而是**彻底不用浮点边界减 epsilon 来找格子，改用整数索引落地**：

```glsl
// 正方向：落到下一盒的起点；负方向：落到旧盒的最后一格
int q16x = u_off.x + ((((ix - u_off.x) >> 4) + stx) << 4);
ix = (stx > 0) ? q16x : (q16x + 15);
bx = float((stx > 0) ? ix : (ix + 1));   // bx 是边界平面坐标
```

这条“整数落地”原则在 B 分支里早就用上了（源码注释里写着“浮点 +1e-4 会推不过去→原地死跳”），A 分支后来才对齐。**教训：射线追踪里的“边界归属”是离散拓扑问题，不要用浮点 epsilon 去猜；能用整数算的格子索引用整数算。**

### 3.2 B 分支：4³ 块跳

如果粗盒非空，但当前所在的 4³ 块 `cm4.x | cm4.y == 0`，说明这 64 个格全空。B 分支取 `tj = min(t4x, t4y, t4z)`，直接跳到块出口：

```glsl
int nbx = u_off.x + ((g4x + bx1) << 2);
if (t4x <= tj + 1e-5) {
    face = 0;
    ix = (d.x > 0.0) ? nbx : (nbx - 1);
    bx = float(nbx);
}
```

这里是整数落地：正方向跨到块起点 `nbx`，负方向退到旧块最后一格 `nbx - 1`。其余两轴同理。跳完重算 `t1/t4`，置 `cg4 = -1`，下一轮重新取块掩码。

B 分支省下的是原本 4³ 块内的另外 3 次逐格 DDA——注意它**不是 64 格全跳**：因为射线进入空块时，可能只走块的一部分，`min(t4)` 算的是到块出口的最短参数，跳过去后落在出口外紧邻的那一格。真正 64 格全跳的是 A（整个 16³ 盒为空）。

源码里有一个细节：**B 分支始终启用，即使 `u_skip == 0` 也工作**。因此 `g4x/g4y/g4z` 和 `t4x/t4y/t4z` 的维护不能依赖 `u_skip`；源码注释明确提醒“g4 跟 u_skip 解耦：关掉 16 跳时 B 也得靠它，不然 t4 是过期值”。这是一个很容易在重构时写错的地方。

### 3.3 C/D 分支：保守跳与精确 DDA

如果 A、B 都没走，并且开了 SDF 或金字塔，会先尝试保守跳：

```glsl
// SDF：sd 是格心到最近实体格心的距离（chamfer 进/√2/√3 两遍扫描）
float sd = float(texelFetch(u_sdf, ...).r) * (8.0 / 255.0);
float jump = sd - 1.5;      // 1.5 = 格子半径 0.5 + 半对角 0.87 + chamfer 误差余量
if (jump > 0.6) { ... 跳到 t + jump 落点 ... }
```

金字塔分支类似，先查 16³ 层，不够再查 4³ 层，且要减去“当前点到格心”的距离才是安全下界。它们都要求落地格和当前格不同，否则会原地自跳。`jumped = true` 之后会跳过本轮 DDA 步进，**直接进入落地判定**，避免“跳到一个新格后又立刻加一步”漏格。

都不跳时，精确 1³ DDA：

```glsl
if (t1x < t1y) {
    if (t1x < t1z) { ix += stx; t1x = abs(float(ix + bx1) - x0) * tdx; axs = 0; }
    else           { iz += stz; t1z = abs(float(iz + bz1) - z0) * tdz; axs = 2; }
} else {
    if (t1y < t1z) { iy += sty; t1y = abs(float(iy + by1) - y0) * tdy; axs = 1; }
    else           { iz += stz; t1z = abs(float(iz + bz1) - z0) * tdz; axs = 2; }
}
face = axs;
if (min(min(t1x, t1y), t1z) > FARFOG) break;
```

注意这里 `t1` 是从原点公式重新算的，不是 `t1x += tdx` 累加。原因是浮点累加会积累微差，让“开了跳跃”和“暴力逐格”的到达时刻出现漂移；源码在 SDF/金字塔落地后也专门从原点重算 `t1`，就是为了让两条路径的输出逐像素一致。

只有刚走的那根轴可能跨越 4³/16³ 块边界，因此只检查该轴：若 `g4` 变了就重置 `t4` 并让 `cg4 = -1`；若 `g16` 变了就重置 `t16` 并重新查 `u_macro`（`ch = true` 时若新粗盒为空，直接 `continue` 回顶部交给 A 跳）。

---

## 4. 工作者视角：LDS 窗口与持久线程

兔跳要快，光有算法不够，还要让它适应 GPU。

### 4.1 每个工作组搬 64 个块掩码到 LDS

一个工作组 32 个线程，负责 8×4 的 tile。进入帧循环前，每个工作组会把**相机所在块附近 4×4×4 的块窗口**共 64 个 `uvec2` 搬进共享内存 `sh_m4[64]`：

```glsl
if (tid == 0) { sh_bx = cbl.x - 2; sh_by = cbl.y - 2; sh_bz = cbl.z - 2; }
barrier();
for (int k = tid; k < 64; k += 32) {
    int lx = k & 3, ly = (k >> 2) & 3, lz = k >> 4;   // k = lx + 4*ly + 16*lz
    int qx = sh_bx + lx, qy = sh_by + ly, qz = sh_bz + lz;
    sh_m4[k] = ... ? m4[(qx * MY + qy) * MZ + qz] : uvec2(0u, 0u);
}
barrier();
```

窗口内查掩码走 LDS（`block_mask` 先算 `lx = qx - sh_bx` 等局部坐标），出窗口才回 SSBO。为什么只搬“相机附近”的窗口？因为大多数可见射线在相机附近就命中；远处的空气段由 A 跳一次跳掉，根本不需要逐渐访问块掩码。每个 tile 32 个像素共用这 64 项，LDS 带宽开销被摊薄。

另外，当前格所在的块掩码通过 `cg4` 缓存：只要没跨 4³ 块边界，同一块内的单格步进不会每步重新算 `qi0`/重新读 SSBO。

### 4.2 持久工作组

v1.3.0 把“每个 tile 启一个工作组”改成了固定发射 256 个持久工作组：

```glsl
for (;;) {
    if (tid == 0) sh_batch = atomicAdd(work[0], u_batch);
    barrier();
    uint b0 = sh_batch;
    if (b0 >= u_ntiles) break;
    // 依次处理 [b0, min(b0 + u_batch, u_ntiles)) 这些 tile
}
```

`u_batch` 默认按 `max(1, min(64, ntiles / (wg * 32)))` 计算：480×300 时每批 1 个 tile，4K 时约 31 个。最后一个退出的工作组在着色器里把 `work[0]`、`work[1]` 清零，下一帧直接复用，不需要 CPU 每帧重置队列。

持久线程本身对高分辨率约有 +3~5% 的收益，低分辨率 480×300 因为 per-tile 同步/原子开销反而略慢 1~2%；这个权衡和实测见 README 性能节。

---

## 5. 正确性自检：跳跃关闭时必须逐像素一致

兔跳的所有开关都是**纯优化**：`u_skip=0`、`u_sdfon=0`、`u_pyron=0` 只改变速度，不能改变任何像素结果。这是这类优化最重要的不变量，也是最容易藏 bug 的地方。

仓库里的 1³ 暴力参照路径（三个开关全关）可以作为参考实现。在引擎副本或测试脚本里，用相同相机、相同场景渲染两次：

- 参考：`skip16=False, sdf=False, pyr=False`
- 优化：`skip16=True, sdf=True, pyr=False`（或按版本默认）

对比 `eng.read()` 的 RGB 数组和深度。开发过程中一组典型验证是：

- 20 个随机远视角（含远处 ±2048 边界附近）逐像素 diff；
- 修复 A 分支浮点边界 bug 前，一个坏视角出现 3,026~3,351 个天空色误判像素；改成整数落地后 diff 为 0（仅个别边缘 1 级色差）；
- 默认场景开关 MIP 开/关逐像素对比 32/32 一致；
- 方块 ID 上限从 255 扩到 2048 后，2048 号方块与折叠参照方块 40/40 一致，CPU 打包 vs GPU 回读 64MB 图集逐字节一致。

你可以自己写一个最小校验脚本（不用改引擎）：

```python
# 伪代码：同一场景 / 同一相机 / 同一分辨率，分别用不同开关建引擎
# b1 = load_scene(scene, w); b1['render'].update(skip16=False, sdf=False, pyr=False)
# b2 = load_scene(scene, w); b2['render'].update(skip16=True,  sdf=True,  pyr=False)
# e1 = make_engine(ctx, b1, rw=w, rh=h); e2 = make_engine(ctx, b2, rw=w, rh=h)
# 各自 render 若干帧后 read()，比较 np.count_nonzero(np.any(a != b, axis=-1))
```

注意：不要让两个引擎共享同一套 `b['render']` 字典后再修改，`load_scene` 每次返回独立字典即可。若只在同一进程里顺序测，用同一个 `ctx` 建两个引擎时各自 `release()` 前不要删掉共享资源。

---

## 6. 实测：可复现的基准与负结果

### 6.1 基准脚本

仓库附带 `tools/bench.py`，不修改引擎，直接加载最新 release 文件：

```powershell
# 在仓库根目录；PowerShell / cmd 都行
python tools/bench.py

# 只测三档，指定批次和预热时间
python tools/bench.py --res 3840x2160 1920x1080 480x300 --frames 30 --rounds 5 --warmup-seconds 3
```

脚本做四件事：

1. 每一档分辨率单独建独立 GL 上下文（compute 后端 `require=430`；`--backend fragment` 时 `require=410`）；
2. `load_scene(scene, rw)` 取固定相机（`scenes/demo_big`，`pos=[64,42,8]`、`yaw=0`、`pitch=0.36`），并让 `fl` 随 `rw` 换算以保持相同 FOV；
3. 持续预热 3 秒，让 GPU 进入 boost 时钟；
4. 用 `GL_TIME_ELAPSED` 包住 30 次 `render()` 调用为一组，测 5 组取中位，换算 `ms = q.elapsed / 1e6`（moderngl 5.x 的 `q.elapsed` 单位是纳秒）。

### 6.2 本机数据（2027-01-01，Intel Arc 140T 核显）

环境：Windows、Python 3.14.4、moderngl 5.13.0、numpy 2.5.3；采集时引擎为 v1.5.2（v1.6.0 的 compute 后端沿用同一路径，算法未变，数值口径可比）；`scenes/demo_big`；默认世界、视距 80；AO + skip16 + SDF + MIP 开，pyr 关。

| 分辨率 | 像素数 | 中位帧时间 | FPS |
|---|---:|---:|---:|
| 480×300 | 144,000 | 0.461 ms | 2168.2 |
| 640×400 | 256,000 | 0.765 ms | 1307.0 |
| 1920×1080 | 2,073,600 | 5.238 ms | 190.9 |
| 2880×1800 | 5,184,000 | 12.110 ms | 82.6 |
| 3840×2160 | 8,294,400 | 19.478 ms | 51.3 |

**一个必须说清楚的口径**：上表是按 `4K → 2880×1800 → 1080p → 640×400 → 480×300` 的顺序测得的。低分辨率一帧太短，核显还没完成时钟拉升就测完了：如果先冷启动测 480×300，可能只得到约 700 FPS；先跑 4K 重负载把频率拉满，480×300 才会进入 2000+ FPS 这一档。这不是 shader 变快或变慢，而是 GPU 的 P-state/boost 行为。换一台机器、换驱动或换电源模式，请以你自己跑出的 `tools/bench.py` 为准。

另外，帧率对视角也非常敏感：低头看近处地面，射线几格就命中；抬头看天，大量射线要一路走到 80 格雾界才放弃。README 里保留了不同视角与历史版本的对比数据。

### 6.3 哪些优化最后被拿掉了（负结果）

> 这节是工程记录，不是“成功案例”；负结果对复现同样重要。

- **逐 lane 光线压缩（持久光线槽 + 组内队列）**：在 Intel Arc 的 SIMT 上，因 INIT 阶段的散列化开销太大，实测慢 25% 以上，达到止损线后没有合入。最终采用结构更简单的持久工作组调度 + tile 批处理。
- **全量 SDF 距离场作主加速**：在纯方块世界里是约 −5% 的负收益（方块几何本身已经是硬边界、格子对齐），默认打开只是为了以后同一套求交代码能吃掉任意形状；它不是当前帧率的主要贡献者。
- **金字塔 4/16 格跳**：同样收益很小，默认关闭。
- **纹理数组改 2D 图集 / W3D 从 uint8 扩到 uint16**：对性能的影响都在噪声内（配对帧时间比约 0.998~1.006），但解决了 Intel 2048 层纹理数组上限和 2048 个方块 ID 的容量问题。

---

## 7. 如何修改与复现实验

v1.6.0 起着色器不再内嵌，直接改 `shader/` 下的平台文件：Windows/Linux 主着色器是
`shader/boundlope-compute-Windows-Linux.glsl`，macOS 静态核心对应 `shader/boundlope-fragment-macOS.glsl`。
v1.6.0 的 `shader/boundlope.glsl` 与 `tools/embed_shader.py` 已废弃，v1.6.0 完成后移除（期间保留为历史文件）。

```powershell
# 改完 Windows/Linux 主着色器后，运行平台发布文件并按 F6 热重载（或加 --watch）
python BoundLopeGL-v1.6.0-Windows.py scenes/demo_big --watch

# 编译检查全部平台 shader（GL 4.1 fragment + GL 4.3 compute）
python tools/check_shaders.py
```

一次最小化的兔跳实验流程：

1. 复制一份引擎（或直接改 draft），在 `shader/boundlope-compute-Windows-Linux.glsl` 里找 `for(int it=0;it<MAXIT;it++)`；
2. 临时把 `if(!landed&&u_skip!=0&&e16)` 的 `u_skip!=0` 去掉或把场景 `skip16` 改为 `false`，观察 480×300 与 1080p 帧时间变化；
3. 用 1³ 暴力路径做逐像素 diff，确认任何跳跃改动没有改变画面；
4. 保存 shader 后按 F6 热重载（或重启 / `--watch`），再跑 `python tools/bench.py`；
5. 如果测 480×300，一定按脚本默认的“高分辨率先测”顺序或先做 3 秒预热，否则你测到的是显卡低频状态。
6. v1.6.0 若在 Windows 上验证 macOS 后端，加 `--backend fragment`；Mac 实机用 `python tools/macOS-smoke.py` 采集报告。

复现材料索引：

- 引擎：`BoundLopeGL-v1.6.0-Windows.py` / `-Linux.py` / `-macOS.py`（平台发布文件；源稿 `BoundLopeGL-draft6.py`；历史 v1.5.2 仍在原处不动）
- 着色器：`shader/boundlope-compute-Windows-Linux.glsl`、`shader/boundlope-fragment-macOS.glsl` 及对应 present 文件
- 基准：`tools/bench.py`（支持 `--backend` / `--shader-dir`）
- 着色器检查：`tools/check_shaders.py`；热重载：`F6` / `--watch`
- macOS 冒烟：`tools/macOS-smoke.py`
- 场景：`scenes/demo_big/`（默认世界与相机）
- 视觉一图流：[`docs/assets/performance-poster.png`](assets/performance-poster.png)
- 20 秒实测 FPS 演示：[`docs/assets/fps-demo.gif`](assets/fps-demo.gif)（静态预览 [`assets/fps-demo-preview.png`](assets/fps-demo-preview.png)）
- 项目主页：<https://github.com/ProgrammingCreative/BoundLopeGL>
- 演示视频（B 站「编程王国」）：<https://www.bilibili.com/video/BV1y3C2zYEmi/>

---

## 8. 一页速查

```text
世界 128×96×128 格
 ├─ 16³ 粗盒 (8×6×8=384)：u_macro int，0=空
 │    └─ A 跳：u_skip!=0 且空 → t16=min(t16x,t16y,t16z)，整数边界落地，重算 t1/t4/t16
 ├─ 4³ 块 (32×24×32=24576)：m4 uvec2，64 bit
 │    └─ B 跳：cm4==0 → t4=min(t4x,t4y,t4z)，整数边界落地，省 3 次逐格
 └─ 1³ 格：qb = lx + 4*ly + 16*lz
      ├─ bit=0 → 空气，continue
      └─ bit=1 → 读 u_w3d (R16UI) → 着色 / 实例 / 雾
```

**三条不变量，重构时先检查它们：**

1. `t1/t4/t16` 必须始终对应当前格/块/粗盒的下一根轴边界。数学上它们都等于从原点 `O` 到该边界的射线参数：初始化和 1³ DDA 用原点公式算，A/B 落地后用 `tj + |新边界 - 落点| * td` 递推；两条路径必须一致，精确路径从原点重算就是为了消掉浮点微差。任何跳跃后三套值要么一起重算，要么一起作废重取。
2. 跳跃落点必须用整数格索引决定，不能用浮点边界 ±ε 去猜；跨越轴之外的轴保持 `floor(落点)`。
3. 跳跃落地后必须让新格经过底部掩码/方块判定；精确 DDA 步进一次只能推进一根轴。

兔跳不是魔法：它只是把“射线大部分时间都在空气里”这个事实，变成 16³、4³、1³ 三级可预测的离散跳跃。把每一级的边界算对、位布局排对，然后让 GPU 的每个线程组用同样的节奏去跳——剩下的就是显卡的事。

---

*本文对应 BoundLopeGL v1.5.2；项目以 GPLv3 发布。文中所有帧时间均可用 `tools/bench.py` 在支持 GL 4.3 的机器上复现。*
