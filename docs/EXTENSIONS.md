# 扩展系统与热重载

v1.6.0 给 BoundLopeGL 加了一个很小的扩展运行时，目标不是做重型插件框架，而是让写模块的人只关心自己的 `.py` 文件：放进 `extensions/`，写一个 `register(api)`，启动自动发现；保存后按 F7 或开 `--watch` 就能热重载，失败不会把正在跑的程序弄坏。

## 三步上手

在仓库/发布包根目录：

```text
extensions/
  hello.py
```

```python
def register(api):
    api.state.setdefault('frames', 0)

    @api.on_frame
    def tick(dt, engine, api):
        api.state['frames'] += 1

    @api.command('frames')
    def get_frames():
        return api.state['frames']

    api.log('loaded')
```

直接运行：

```bash
python BoundLopeGL-v1.6.0-Windows.py scenes/demo
```

启动时会自动扫描程序旁的 `extensions/`，打印：

```text
[ext] 已加载 hello（frames）
[ext:hello] loaded
```

## 发现与加载规则

- 默认目录：程序所在目录旁的 `extensions/`；如果不存在，再看当前工作目录的 `extensions/`。
- 自动扫描顶层 `*.py`（按文件名排序）；以下划线 `_` 开头的文件跳过（例如 `_helper.py` 可被其他扩展 import，但不会被当成扩展加载）。
- 显式目录：`--extensions DIR`（可重复），此时只扫描给定目录，不再看默认目录。
- 显式文件：`--extension FILE`（可重复），即使文件名以下划线开头也会加载。
- 关闭自动扫描：`--no-extensions`（仍可配合 `--extension FILE` 单独加载指定文件）。
- 扩展目录会被加入 `sys.path`，所以同目录的辅助模块可以直接 `import helper`。
- 每个扩展必须提供 `def register(api): ...`；缺失或抛异常时只打印错误，不阻止主程序继续运行。

## API

`register(api)` 拿到的 `api` 对象：

| 属性 / 方法 | 说明 |
|---|---|
| `api.engine` | 当前 `BoundLopeGL` 引擎实例 |
| `api.backend` | `'compute'` 或 `'fragment'` |
| `api.capabilities` | 能力字典（只读快照），见下表 |
| `api.require(*caps)` | 缺少任一能力则抛 `RuntimeError`，适合在 `register` 里做平台检查 |
| `api.state` | 该扩展的持久状态字典；按扩展文件真实路径保存，**跨热重载保留** |
| `api.on_frame(fn)` | 注册每帧回调，签名为 `fn(dt, engine, api)`（可少写参数，0~3 个都兼容） |
| `api.on_key(fn)` | 注册按键回调，签名为 `fn(key, engine, api)`（`key` 是 pygame 键码） |
| `api.on_unload(fn)` | 注册卸载回调，签名为 `fn(engine, api)` |
| `api.command(name, fn=None)` | 注册命令；可直接传函数或作为装饰器使用 `@api.command('name')` |
| `api.log(*args)` | 打印带 `[ext:名字]` 前缀的日志 |

回调签名裁剪规则：引擎用 `inspect.signature` 看函数能接几个位置参数，按顺序截取。例如 `def tick():`、`def tick(dt):`、`def tick(dt, engine):`、`def tick(dt, engine, api):` 都能工作；带 `*args` 的会收到完整参数。

模块级可选钩子：

```python
def unload(api):
    ...
```

会在重载/卸载时被调用；`api.on_unload` 注册的回调也会被调用。

### 命令

命令目前可由 Python 侧调用：

```python
extmgr.run_command('frames')          # 唯一命令名时
extmgr.run_command('hello.frames')    # 多个扩展重名时用 "扩展名.命令"
```

`ExtensionManager` 实例保存在 `main()` 的局部变量中；如果扩展想暴露自己的命令给其他 Python 代码，可以通过 `api.manager.run_command` 在扩展之间调用。

### 能力字典

| key | compute 后端 | fragment 后端（macOS） |
|---|---:|---:|
| `backend` | `'compute'` | `'fragment'` |
| `compute_shader` | `True` | `False` |
| `static_instances` | `True` | `False` |
| `dynamic_instances` | `True` | `False` |
| `shader_reload` | `True` | `True` |
| `extension_reload` | `True` | `True` |

示例：

```python
def register(api):
    @api.on_frame
    def tick(dt, engine, api):
        # 只有 compute 后端才有动态实例接口
        if api.capabilities.get('dynamic_instances'):
            pass
```

或者一开始就拒绝在不支持的平台加载：

```python
def register(api):
    api.require('dynamic_instances')
```

## 热重载

- `F7`：重载全部扩展；会重新执行所有文件的 `register`（保留 `api.state`），发现新文件、卸载已删除文件。
- `F6`：只重载 shader；不重载扩展。
- `F5`：shader + 扩展全部重载。
- `--watch`：每 0.5 秒检查一次文件内容签名（mtime + size + sha1）；扩展变化自动重载，shader 变化自动重载。

原子替换与失败回滚：

1. 新版本先完整编译、执行、调用 `register(api)`。
2. 任何一步失败：删除临时模块、恢复 `api.state` 到重载前的浅拷贝、旧模块和旧回调继续生效，只打印错误。
3. 成功后：调用旧模块的 `on_unload` / 模块级 `unload`，然后切换到新模块。
4. `on_frame` 回调运行中抛异常：打印 traceback 并移除该回调，不影响其他扩展和渲染。
5. `on_key` / `on_unload` 抛异常只记录日志，不中断主循环或重载流程。

状态保留是“同一个 `dict` 对象”级别：重载时 `api.state` 是原来的字典，所以扩展可以把计数器、缓存、句柄放在里面。失败回滚只做浅拷贝恢复，不会深拷贝自定义对象。

## 命令行一览

```text
--extensions DIR     额外/指定扩展目录（可重复；指定后不扫描默认目录）
--extension FILE     单独加载某个 .py（可重复）
--no-extensions      关闭默认 extensions/ 自动扫描
--watch              开启自动热重载（0.5s 轮询）
--shader-dir DIR     指定 shader/ 目录
--backend auto|compute|fragment
```

快捷键：`F5` 全部重载、`F6` 只 shader、`F7` 只扩展。

## 最小示例：按平台分支

```python
def register(api):
    if api.capabilities['backend'] == 'fragment':
        api.log('macOS 静态核心模式：跳过动态实例扩展')
        return

    @api.on_frame
    def tick(dt, engine, api):
        # Windows/Linux compute 后端可用：这里只演示能力判断，不要每帧 spawn
        pass
```

## 限制

- 扩展只在主线程、帧边界执行；不要在里面开长阻塞循环，否则会卡住渲染。
- 不提供沙箱：扩展代码拥有和主程序相同的 Python 权限，只加载你信任的文件。
- 仅自动扫描顶层 `*.py`；扩展目录里的子目录不会被递归当作扩展加载。
- 主循环里的自动检查依赖 `--watch`；不开 `--watch` 时仍可用 `F5/F6/F7` 手动触发。
- 热重载只重编译程序当前使用的平台 shader 文件；不会切换后端。
