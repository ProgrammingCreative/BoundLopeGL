# v1.6.0 跨平台架构与构建说明

v1.6.0 的目标不是“把 Windows 代码原样搬过去”，而是把着色器从 Python 主程序里拆出来，按平台和角色分文件，并为 macOS 补一套 OpenGL 4.1 能跑的后端。

## 文件命名

| 文件 | 平台 / 后端 | 作用 |
|---|---|---|
| `shader/boundlope-compute-Windows-Linux.glsl` | Windows / Linux，GL 4.3 compute | 主光线追踪：三级跳、AO、图集、MIP、静态/动态实例 |
| `shader/boundlope-present-vert-Windows-Linux.glsl` | Windows / Linux | present 全屏三角形顶点 |
| `shader/boundlope-present-frag-Windows-Linux.glsl` | Windows / Linux | present 采样输出 |
| `shader/boundlope-fragment-macOS.glsl` | macOS，GL 4.1 fragment | 主光线追踪静态世界核心 |
| `shader/boundlope-present-vert-macOS.glsl` | macOS | present 顶点，同时是 fragment 主程序的全屏顶点 |
| `shader/boundlope-present-frag-macOS.glsl` | macOS | present 采样输出 |

主程序不内嵌任何 GLSL。运行时按后端从 `shader/` 读取文件；发布包必须带 `shader/` 目录。旧 `shader/boundlope.glsl` 和 `tools/embed_shader.py` 已废弃，v1.6.0 完成后移除；期间保留为历史文件，不再被引擎读取。

`shader/` 查找顺序：显式 `shader_dir=` / `--shader-dir` → 环境变量 `BOUNDLOPE_SHADER_DIR` → 程序所在目录的 `shader/` → 当前工作目录的 `shader/`。

## 两套后端

### Windows / Linux：GL 4.3 compute 后端

- 与 v1.5.2 相同的持久工作组模型：固定发射 `wg` 个工作组（默认 256），循环抢 8×4 tile。
- `4³` 块掩码走 SSBO（`buf_m4`）；统计计数与 work 队列也是 SSBO。
- 支持：静态世界、静态模型实例（IID）、动态实例/动态体素（DYNV/ENT）、`--stat`、SDF/金字塔、MIP、AO、skip16。
- 渲染分辨率要求宽整除 8、高整除 4（工作组 8×4）。

### macOS：GL 4.1 fragment 后端

macOS 最高提供 OpenGL 4.1 Core，没有 GL 4.3 的 compute shader、SSBO、shared memory、barrier、atomicAdd、imageStore 和持久工作组。因此主程序改成“全屏三角形 + fragment shader，每像素一条射线”：

- `4³` 块掩码从 SSBO 改成 `RG32UI` 2D 纹理 `u_m4`：`idx=(qx*MY+qy)*MZ+qz`，`texelFetch(u_m4, ivec2(idx&1023, idx>>10), 0).rg`。世界尺寸上限 1024 时最多 `256³=16,777,216` 个掩码，宽 1024 共 16384 行；macOS GL 4.1 需要确认 `GL_MAX_TEXTURE_SIZE` 足够（M1 为 16384）。超过时引擎会明确报错。
- 去掉 LDS 窗口、tile 队列、原子统计和持久工作组；每个 fragment 直接按 `gl_FragCoord.xy` 发光线。
- 输出到内部 RGBA8 纹理（`eng.img`），再由外部 present pass 贴到窗口。
- 首版范围：**静态世界核心**，包括六面图集、MIP、AO、skip16、SDF/金字塔。静态模型实例（`IID`）和动态实例/动态体素（`DYNV`/`ENT`）首版明确抛出 `NotImplementedError`；`--stat` 会被关闭并打印提示。扩展用 `api.capabilities` / `api.require(...)` 判断平台。
- 分辨率不受 8×4 限制，但 SDF/金字塔仍按内部补齐到 16 的倍数计算。

两套后端共用同一份 ray tracing 主体和同一套 Python 数据层；在 Intel Arc 140T、`scenes/demo_big`、480×300、同一相机参数下，Windows 上强制跑 GL 4.1 fragment 后端与 GL 4.3 compute 后端的 RGB 输出和深度缓冲区逐像素完全一致（0 差异）。

## 运行时选择与 API

```python
import moderngl, BoundLopeGL_draft6 as blg

# compute 后端（Windows/Linux）
ctx = moderngl.create_standalone_context(require=430)
eng = blg.make_engine(ctx, b, rw=480, rh=300, backend='compute')

# fragment 后端（macOS，或 Windows 上强制测试）
ctx = moderngl.create_standalone_context(require=410)
eng = blg.make_engine(ctx, b, rw=640, rh=400, backend='fragment')
```

- `backend=None` 按平台自动选择：macOS → `fragment`，其余 → `compute`。
- `make_engine(..., shader_dir=..., backend=...)`、`BoundLopeGL(..., shader_dir=..., backend=...)`。
- 发布脚本会把 `_BUILD_TARGET` 写成 `windows` / `linux` / `macos`，因此平台发布文件默认就是对应后端。
- 命令行：`--backend auto|compute|fragment`、`--shader-dir DIR`。

## 热重载

- `eng.reload_shaders()`：重新读取当前后端的 trace shader 并编译；失败时旧 program 保持不动。
- `_Blit.reload()`：重新编译 present pass；失败时旧 program 保持不动。
- 窗口快捷键：`F5` 全部重载（shader + 扩展），`F6` 只重载 shader，`F7` 只重载扩展。
- `--watch`：每 0.5 秒检查 shader 文件内容签名（mtime + size + sha1），变化时自动走热重载；扩展由扩展管理器同步轮询。
- 修改着色器不再需要同步回 `.py`；直接保存 `shader/` 下对应文件，按 F6 或开启 `--watch` 即可。

## 构建发布

```bash
python tools/build_release.py
```

生成：

- 仓库根目录：`BoundLopeGL-v1.6.0-Windows.py`、`-Linux.py`、`-macOS.py`（用于直接运行；依赖根目录 `shader/`、`extensions/`、`scenes/`）
- `dist/BoundLopeGL-v1.6.0-Windows/`、`-Linux/`、`-macOS/`：平台独立目录，包含对应平台程序、完整 `shader/`（6 个平台文件，便于 `check_shaders.py` 与 `--backend` 强制测试）、`extensions/`、`scenes/`、`docs/`、`tools/`、`requirements.txt` 等
- 对应 `.zip`
- `dist/SHA256SUMS-v1.6.0.txt`

发布物不再是裸 `.py` 单文件。历史 `BoundLopeGL-release-v1.5.2.py` 等旧文件保持不变，不参与 v1.6.0 构建。

## 验证清单

```bash
# 1) 所有平台 shader 编译检查（Windows/Linux 应 compute+fragment 都 PASS；macOS 上 compute SKIP）
python tools/check_shaders.py

# 2) 可复现基准（默认选中最新平台发布文件）
python tools/bench.py --res 480x300 640x400 1920x1080
python tools/bench.py --backend fragment --res 480x300 640x400

# 3) 窗口冒烟（1 帧）
python BoundLopeGL-v1.6.0-Windows.py scenes/demo --res 480 300 --frames 1 --no-extensions
python BoundLopeGL-v1.6.0-Windows.py scenes/demo --res 480 300 --frames 1 --backend fragment --no-extensions
```

macOS 验证在朋友机器上执行：

```bash
git clone <仓库地址> BoundLopeGL
cd BoundLopeGL
pip install -r requirements.txt
python tools/macOS-smoke.py
```

`tools/macOS-smoke.py` 会采集 GL 版本/渲染器、三个 macOS shader 的 SHA-256、编译状态、固定场景渲染帧率、中心像素和 checksum，写出：

- `macos-smoke-report.txt`
- `macos-smoke-report.png`

把这两个文件回传即可判断 M1 上 fragment 后端是否正常。不能远程控制那台 Mac，所有验证都靠这份报告。

## 已知限制

- macOS fragment 后端首版不支持静态实例（IID）、动态实例/动态体素（DYNV/ENT）；带这些内容的场景会明确报错，而不是静默画错。
- 动态实例和 `--stat` 仍只在 compute 后端可用。
- 发布包必须保持 `shader/` 与程序同级（任意平台目录结构同理）。
- 跨平台打包不包含自动依赖安装；仍需 `pip install -r requirements.txt`。
