# -*- coding: utf-8 -*-
# BoundLopeGL -- shader embed tool
# Copyright (C) 2026 <ProgrammingCreative>
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""把 shader/boundlope.glsl 拼回 BoundLopeGL 那个单文件里。

为什么要有这一步：着色器单独放一个文件才好编辑（语法高亮、diff 干净），但发布出去的东西必须是
一个自包含的 .py —— 用户 clone 仓库、跑对应版本的那个文件，不许再依赖第二个文件。所以 .glsl 是
作者编辑的源码，.py 里那份是它生成出来的副本，这个工具就是两者之间的同步。

    python tools/embed_shader.py BoundLopeGL-draft4.py            # 写回
    python tools/embed_shader.py BoundLopeGL-draft4.py --check    # 只比对，不同步就退出码 1

改着色器的流程：改 shader/boundlope.glsl → 跑一次这个 → 跑引擎。
忘了跑的那一步，--check 会当场抓住，不会让 .py 里那份悄悄落后。
"""
import os, sys, hashlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OPEN = "GPU_CS='''"


def locate(text):
    """找出 .py 里 GPU_CS 那段，返回 (body 起点, body 终点, 该文件的换行符)。"""
    i = text.find(OPEN)
    if i < 0:
        raise SystemExit("目标文件里没有 %s，不像是引擎文件" % OPEN)
    i += len(OPEN)
    j = text.find("'''", i)
    if j < 0:
        raise SystemExit("GPU_CS 没有闭合的 '''")
    nl = "\r\n" if "\r\n" in text[:4000] else "\n"
    return i, j, nl


def load_shader(path, nl):
    """着色器文件读进来，统一成目标文件用的换行符，结尾只留一个换行。"""
    src = open(path, encoding="utf-8").read().replace("\r\n", "\n").replace("\r", "\n")
    src = src.rstrip("\n") + "\n"
    return src.replace("\n", nl)


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    check = "--check" in argv
    if not args:
        print(__doc__)
        return 2
    target = os.path.abspath(args[0])
    shader = os.path.abspath(args[1]) if len(args) > 1 else os.path.join(ROOT, "shader", "boundlope.glsl")
    if not os.path.exists(shader):
        raise SystemExit("找不到着色器：%s" % shader)

    text = open(target, "rb").read().decode("utf-8")
    i, j, nl = locate(text)
    old = text[i:j]
    new = nl + load_shader(shader, nl)          # 开头那个换行是 ''' 后面原本就有的

    tag = "一致" if old == new else "不一致"
    print("着色器 %s" % shader)
    print("  行数 %d   目标 %s" % (new.count(nl), os.path.basename(target)))
    print("  .py 里现在那份：%d 字符  sha %s" % (len(old), hashlib.sha256(old.encode("utf-8")).hexdigest()[:16]))
    print("  .glsl 算出来：  %d 字符  sha %s" % (len(new), hashlib.sha256(new.encode("utf-8")).hexdigest()[:16]))
    print("  → %s" % tag)

    if check:
        if old != new:
            print("跑一下不带 --check 的那条命令把着色器同步进去")
            return 1
        return 0
    if old == new:
        print("没变化，不写盘")
        return 0
    open(target, "wb").write((text[:i] + new + text[j:]).encode("utf-8"))
    print("已写回 %s" % target)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
