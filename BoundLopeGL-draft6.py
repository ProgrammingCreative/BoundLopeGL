# -*- coding: utf-8 -*-
# BoundLopeGL -- compute-shader voxel ray tracer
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

"""BoundLopeGL —— 体素光线追踪引擎（v1.6.0 跨平台 / 外部 shader / 扩展与热重载）

一个像素一条射线，三级跳：16³ 粗盒 → 4³ 块掩码 → 1³ 逐格精算。
程序本体不再内嵌 GLSL：着色器在 shader/ 目录，按平台和角色分文件，运行时读取、编译、可热重载。

【运行文件与着色器】
    Windows / Linux (GL 4.3 compute 后端)：
      shader/boundlope-compute-Windows-Linux.glsl          主光线追踪 compute shader
      shader/boundlope-present-vert-Windows-Linux.glsl     present 全屏三角形顶点
      shader/boundlope-present-frag-Windows-Linux.glsl     present 采样输出
    macOS (GL 4.1 fragment 后端，首版静态世界核心)：
      shader/boundlope-fragment-macOS.glsl                 主光线追踪 fragment shader（RG32UI 掩码纹理）
      shader/boundlope-present-vert-macOS.glsl             present / 全屏三角形顶点
      shader/boundlope-present-frag-macOS.glsl             present 采样输出
    发布包必须带同目录 shader/（或 --shader-dir / BOUNDLOPE_SHADER_DIR 指定）。
    macOS 首版对静态实例（IID）、动态实例/动态体素（DYNV/ENT）、--stat 明确不支持或关闭；
    模块用 api.capabilities / api.require(...) 按平台判断。

【扩展与热重载】
    extensions/*.py 自动发现；每个文件写 def register(api): ... 即可。支持 on_frame / on_key /
    on_unload / command / state（跨重载保留）/ capabilities / log / require。
    命令行：--extensions DIR、--extension FILE、--no-extensions、--watch；
    窗口快捷键：F5 重载全部、F6 只重载 shader、F7 只重载扩展；失败保留旧 program / 旧模块。

【怎么用】
    python BoundLopeGL-v1.6.0-Windows.py scenes/demo                 # 开窗口，要 pygame-ce
    python BoundLopeGL-v1.6.0-Windows.py scenes/demo --res 640 400 --view-dist 128 --watch
    eng=make_engine(ctx,b,rw=480,rh=300,backend='compute')           # 或 backend='fragment'
    eng.sync(W3D,LIGHT,BLIGHT,MACRO)                                # 只在世界真变了才调
    eng.render((cx,cy,cz),yaw,pitch,OX,OZ,LD,sheep,AO_ON,SKIP16,FL)
    eng.spawn('滚球');eng.dyn_tick(dt);eng.render(...)                # 动态实例（compute 后端）
    eng.reload_shaders()                                            # 热重载 shader/ 文件

【核心特性】
    _pack_m4      4x4x4 一块一个 uint64 位掩码；compute 用 SSBO，fragment 用 RG32UI 2D 纹理
    _sdf_sweep    chamfer 1/√2/√3 两遍扫描算距离场；_sdf_patch 局部补丁
    兔跳         16³ 粗盒 A 分支、4³ 块掩码 B 分支、SDF/金字塔 C 分支、1³ 精确 DDA
    方块贴图     六面贴图 + 五级手工 mip 金字塔全塞进 RGBA8UI 2D 图集；方块 ID 0..2048
    世界尺寸     三轴 1..1024；视距 1..1024 默认 80；分辨率默认 480x300（compute 宽整除 8 高整除 4）
    调度         compute 持久工作组循环抢 8x4 tile；fragment 每像素一条射线
"""
import math
import os
import sys
import json
import time
import importlib.util
import inspect
import types
import hashlib
import traceback
import numpy as np
try:
    from numba import njit
except Exception:                     # 没装 numba 就只能全图重算，慢但能跑
    def njit(*a,**k):
        def _d(f):return f
        return _d
try:
    import moderngl
except Exception:
    moderngl=None

WX,WY,WZ=128,96,128        # 默认世界尺寸（格）；自定义场景按 .npy 形状或 world.size 来，三轴 1..1024
RW,RH=480,300              # 默认渲染分辨率（宽要整除 8、高要整除 4）；可用 --res 或 BoundLopeGL(rw=,rh=) 改
FARFOG=80.0                # 默认最远命中距离；自定义用 view_dist（1..1024），alpha 存 tmin/view_dist
_WORLD_MAX=1024            # 世界单轴尺寸上限、视距上限
_BLOCK_ID_MAX=2048         # 方块 id 上限（0=空气，1..2048）；W3D 用 uint16 存，贴图图集按最大 id 紧凑分配
_DEFAULT_WS=(WX,WY,WZ)     # 旧场景没写尺寸时的默认世界大小


# 构建时可由 tools/build_release.py 写成 windows / linux / macos；源码默认 auto。
_BUILD_TARGET=None
_SHADER_FILES={
    'compute':{
        'trace':'boundlope-compute-Windows-Linux.glsl',
        'present_vs':'boundlope-present-vert-Windows-Linux.glsl',
        'present_fs':'boundlope-present-frag-Windows-Linux.glsl',
    },
    'fragment':{
        'trace':'boundlope-fragment-macOS.glsl',
        'present_vs':'boundlope-present-vert-macOS.glsl',
        'present_fs':'boundlope-present-frag-macOS.glsl',
    },
}

def _platform_target():
    if _BUILD_TARGET:return str(_BUILD_TARGET).lower()
    if sys.platform=='darwin':return 'macos'
    if sys.platform.startswith('win'):return 'windows'
    return 'linux'

def _default_backend():
    return 'fragment' if _platform_target()=='macos' else 'compute'

def _resolve_shader_dir(shader_dir=None):
    """shader 目录解析顺序：显式参数 > BOUNDLOPE_SHADER_DIR > 程序旁 shader/ > 当前目录 shader/。"""
    cands=[]
    if shader_dir:cands.append(os.path.abspath(shader_dir))
    env=os.environ.get('BOUNDLOPE_SHADER_DIR')
    if env:cands.append(os.path.abspath(env))
    if '__file__' in globals():cands.append(os.path.join(os.path.dirname(os.path.abspath(__file__)),'shader'))
    cands.append(os.path.join(os.getcwd(),'shader'))
    seen=[]
    for d in cands:
        if d in seen:continue
        seen.append(d)
        if os.path.isdir(d):return d
    raise FileNotFoundError('找不到 shader/ 目录；试过 %s。把 shader/ 和程序放在同一目录，或用 --shader-dir 指定'%('、'.join(seen)))

def _shader_path(kind, role, shader_dir=None):
    kind=str(kind).lower()
    if kind not in _SHADER_FILES:raise ValueError('未知着色器后端：%r'%kind)
    if role not in _SHADER_FILES[kind]:raise ValueError('未知着色器角色：%r'%role)
    return os.path.join(_resolve_shader_dir(shader_dir),_SHADER_FILES[kind][role])

def _read_shader(kind, role, shader_dir=None):
    p=_shader_path(kind,role,shader_dir)
    if not os.path.exists(p):
        raise FileNotFoundError('找不到着色器 %s（%s 后端 %s）。发布包必须带上 shader/ 目录'%(os.path.basename(p),kind,role))
    src=open(p,encoding='utf-8').read()
    return src.replace('\r\n','\n').replace('\r','\n')

def _shader_paths(kind, shader_dir=None):
    return {r:_shader_path(kind,r,shader_dir) for r in _SHADER_FILES[kind]}

def _check_ws(shape):      # 世界尺寸校验：三轴 1..1024；返回 int 三元组
    sh=tuple(int(v) for v in shape)
    if len(sh)!=3 or any(v<1 or v>_WORLD_MAX for v in sh):
        raise ValueError('世界尺寸 %r 不合法：三轴都要在 1..%d 之间'%(sh,_WORLD_MAX))
    return sh
def _pad16(n):return (int(n)+15)//16*16
def _pad_dims(ws):return tuple(_pad16(v) for v in ws)     # 内部补齐到 16 的倍数，宏盒/4³掩码/SDF金字塔都整除
def _pad_arr(a,ps,fill=0):      # 逻辑尺寸数组 → 补齐数组（补出来的格子按空气/0）
    a=np.asarray(a);ps=tuple(ps)
    if a.shape==ps:return a
    out=np.full(ps,fill,dtype=a.dtype)
    out[:a.shape[0],:a.shape[1],:a.shape[2]]=a
    return out

def _w3_16(a,nm='W3D'):         # 方块世界统一成 uint16 并校验 id 范围 0..2048；旧 uint8 世界自动升位
    a=np.asarray(a)
    if a.size:
        lo=int(a.min());hi=int(a.max())
        if lo<0 or hi>_BLOCK_ID_MAX:
            raise ValueError('%s 里的方块 id 必须在 0..%d 之间（实际 %d..%d）'%(nm,_BLOCK_ID_MAX,lo,hi))
    return np.ascontiguousarray(a,dtype=np.uint16)

def _pack_m4(W3D):      # 4x4x4 一块一个 uint64 位掩码：bit=lx+4*ly+16*lz，bit0 放第一个格子；W3D 要已补齐到 4 的倍数
    X,Y,Z=W3D.shape;mx,my,mz=X//4,Y//4,Z//4
    a=(W3D!=0).reshape(mx,4,my,4,mz,4).transpose(0,2,4,5,3,1).reshape(mx,my,mz,64)
    p=np.packbits(a,axis=-1,bitorder='little')
    return np.ascontiguousarray(p).view(np.uint64).reshape(mx,my,mz)

# ===== SDF（到最近实体的距离）=====
# 射线在距离场上每步能安全跳 d 格，步数直接按比例掉。用的是 chamfer 1/√2/√3 两遍扫描：
# 正反各扫一遍，每格只看"已经算好"的那半边 13 个邻居，一遍就能把距离传遍全场。
# 关键性质：只会低估、不会高估（实测 23835 格零高估），再乘 0.85 就绝对撞不上东西。
_SDF_CAP=8.0
_SFX=np.array([-1,-1,-1,-1,-1,-1,-1,-1,-1,0,0,0,0],np.int32)
_SFY=np.array([-1,-1,-1,0,0,0,1,1,1,-1,-1,-1,0],np.int32)
_SFZ=np.array([-1,0,1,-1,0,1,-1,0,1,-1,0,1,-1],np.int32)
_SBX=np.array([1,1,1,1,1,1,1,1,1,0,0,0,0],np.int32)
_SBY=np.array([1,1,1,0,0,0,-1,-1,-1,1,1,1,0],np.int32)
_SBZ=np.array([1,0,-1,1,0,-1,1,0,-1,1,0,-1,1],np.int32)
_SQ2=1.41421356;_SQ3=1.73205081
def _nw(dx,dy,dz):
    n=(dx!=0)+(dy!=0)+(dz!=0)
    return 1.0 if n==1 else (_SQ2 if n==2 else _SQ3)
_SFW=np.array([_nw(_SFX[i],_SFY[i],_SFZ[i]) for i in range(13)],np.float32)
_SBW=np.array([_nw(_SBX[i],_SBY[i],_SBZ[i]) for i in range(13)],np.float32)

@njit(cache=True,fastmath=True)
def _sdf_sweep(solid,dist,cap):        # 在 dist 自己的范围内两遍扫描，范围外一律当空
    WX,WY,WZ=dist.shape
    for x in range(WX):
        for y in range(WY):
            for z in range(WZ):
                dist[x,y,z]=0.0 if solid[x,y,z]!=0 else cap
    for x in range(WX):
        for y in range(WY):
            for z in range(WZ):
                d=dist[x,y,z]
                if d<=0.0:continue
                for k in range(13):
                    xx=x+_SFX[k];yy=y+_SFY[k];zz=z+_SFZ[k]
                    if xx<0 or yy<0 or zz<0:continue
                    v=dist[xx,yy,zz]+_SFW[k]
                    if v<d:d=v
                dist[x,y,z]=d
    for x in range(WX-1,-1,-1):
        for y in range(WY-1,-1,-1):
            for z in range(WZ-1,-1,-1):
                d=dist[x,y,z]
                if d<=0.0:continue
                for k in range(13):
                    xx=x+_SBX[k];yy=y+_SBY[k];zz=z+_SBZ[k]
                    if xx>=WX or yy>=WY or zz>=WZ:continue
                    v=dist[xx,yy,zz]+_SBW[k]
                    if v<d:d=v
                dist[x,y,z]=d
    return dist

def _sdf_full(W3D,cap=_SDF_CAP):        # 全图重算，启动时只来一次
    d=np.empty(W3D.shape,np.float32)
    _sdf_sweep((W3D!=0).astype(np.uint8),d,cap)
    return d

def _pyr_down(d,step):   # 一层 2x 保守下采样：8 个子格取 min，再减"格心到子格心"距离 √3/2*step
    X,Y,Z=d.shape
    a=d[:X-(X&1),:Y-(Y&1),:Z-(Z&1)].reshape(X//2,2,Y//2,2,Z//2,2)
    return np.maximum(a.min(axis=(1,3,5))-_SQ3*0.5*step,0.0)
def _pyr_build(d):       # 1 格 → 2 → 4 → 8 → 16 格，返回 4 格层和 16 格层
    l2=_pyr_down(d,1.0);l4=_pyr_down(l2,2.0);l8=_pyr_down(l4,4.0)
    return l4,_pyr_down(l8,8.0)
def _pyr_tex(ctx,l,cap=_SDF_CAP):
    return ctx.texture3d(l.shape[::-1],1,np.clip(l*(255.0/cap),0,255).astype(np.uint8),dtype='u1')

def _sdf_patch(W3D,d,cx,cy,cz,cap=_SDF_CAP):
    # 改一格只重算一个窗口：半径 16 里算，只写回中心半径 8。
    # 因为 cap=8，写回区里任何一格的真实距离都只由 8 格内的格子决定，全在窗口内，
    # 窗口外当空不会影响写回区，所以这个局部结果和全图重算等价。
    WX,WY,WZ=W3D.shape
    R=16;RW=8
    x0=max(0,cx-R);x1=min(WX,cx+R+1)
    y0=max(0,cy-R);y1=min(WY,cy+R+1)
    z0=max(0,cz-R);z1=min(WZ,cz+R+1)
    sub=np.empty((x1-x0,y1-y0,z1-z0),np.float32)
    _sdf_sweep((W3D[x0:x1,y0:y1,z0:z1]!=0).astype(np.uint8),sub,cap)
    wx0=max(0,cx-RW);wx1=min(WX,cx+RW+1)
    wy0=max(0,cy-RW);wy1=min(WY,cy+RW+1)
    wz0=max(0,cz-RW);wz1=min(WZ,cz+RW+1)
    d[wx0:wx1,wy0:wy1,wz0:wz1]=sub[wx0-x0:wx1-x0,wy0-y0:wy1-y0,wz0-z0:wz1-z0]
    return d

# 着色器源码在 shader/ 下的平台文件里；运行时不内嵌 GLSL，由 ShaderStore 直接读取。
def _strip(src,tag):    # 把 //@<tag>_BEGIN@ ... //@<tag>_END@ 整段删掉：没用到的功能连编都不编进着色器
    b0='//@%s_BEGIN@'%tag;e0='//@%s_END@'%tag
    while b0 in src:
        a=src.index(b0);b=src.index(e0,a)
        src=src[:a]+src[b+len(e0):]
    return src

def _build_src(kind,ins,dyn,rw=RW,rh=RH,ws=(WX,WY,WZ),ps=None,view_dist=FARFOG,texcols=16,shader_dir=None):
    """读平台 shader 文件，注入尺寸/视距常量，并按场景剥掉没用的功能块（INS/DYN/MOD）。"""
    ws=_check_ws(ws);ps=_pad_dims(ws) if ps is None else tuple(int(v) for v in ps)
    tc=int(texcols)
    if tc<1 or (tc&(tc-1)):raise ValueError('贴图图集每行图块数 %r 必须是 2 的幂'%(texcols,))
    ts=tc.bit_length()-1
    vd=float(view_dist)
    if not (1.0<=vd<=_WORLD_MAX):raise ValueError('视距 %r 不合法：要在 1..%d 之间'%(view_dist,_WORLD_MAX))
    if abs(vd-80.0)<1e-9:fog0,fogk,maxit=52.0,0.083,128                  # 默认视距 80 与原版逐字一致
    else:fog0=vd*52.0/80.0;fogk=0.083*80.0/vd;maxit=max(128,int(math.ceil(vd*2.0)))
    old='''const int RW=%d,RH=%d,WX=%d,WY=%d,WZ=%d;
const int GX=%d,GY=%d,GZ=%d;
const int MX=%d,MY=%d,MZ=%d;
const float FARFOG=%r;
const float FOG0=%r,FOGK=%r;
const int MAXIT=%d;
const int TEXCOLS=%d,TEXSHIFT=%d;'''%(RW,RH,WX,WY,WZ,WX//16,WY//16,WZ//16,WX//4,WY//4,WZ//4,FARFOG,52.0,0.083,128,16,4)
    new='''const int RW=%d,RH=%d,WX=%d,WY=%d,WZ=%d;
const int GX=%d,GY=%d,GZ=%d;
const int MX=%d,MY=%d,MZ=%d;
const float FARFOG=%r;
const float FOG0=%r,FOGK=%r;
const int MAXIT=%d;
const int TEXCOLS=%d,TEXSHIFT=%d;'''%(int(rw),int(rh),ws[0],ws[1],ws[2],ps[0]//16,ps[1]//16,ps[2]//16,ps[0]//4,ps[1]//4,ps[2]//4,vd,fog0,fogk,maxit,tc,ts)
    kind=str(kind).lower()
    tmpl=_read_shader(kind,'trace',shader_dir)
    src=tmpl.replace(old,new)
    if src==tmpl and new!=old:
        raise ValueError('着色器常量块没匹配上：检查 _build_src 和 shader/%s'%_SHADER_FILES[kind]['trace'])
    if not ins:src=_strip(src,'INS')
    if not dyn:src=_strip(src,'DYN')
    if not (ins or dyn):src=_strip(src,'MOD')      # 模型纹理/调色板只有这两条路用得上
    return src

def _uni(p,name,v):        # uniform 被编译器裁掉（那条分支没编进去）就跳过，别在初始化时炸
    try:p[name]=v
    except KeyError:pass


def _mip_layers(rgba):
    """16x16 RGBA 贴图 → 五级手工 mip 图块数组（16/8/4/2/1），图块号 = 原层 + lod*N。
    RGB 按 alpha 加权平均（透明像素的 RGB 不参与，避免低层发黑），alpha 直接平均；每级 2x2 盒式。"""
    n=rgba.shape[0]
    out=np.zeros((n*5,16,16,4),np.uint8)
    out[:n]=rgba
    f=rgba.astype(np.float32)
    for l in range(1,5):
        s=16>>l;g=16//s
        blk=f.reshape(n,s,g,s,g,4)
        w=blk[...,3:4]/255.0
        sw=w.sum(axis=(2,4))                      # 每块的 alpha 权重和
        rgb=(blk[...,:3]*w).sum(axis=(2,4))/np.maximum(sw,1e-6)
        rgb[sw[...,0]<=0.0]=0.0
        al=blk[...,3].mean(axis=(2,4))
        lev=np.concatenate([rgb,al[...,None]],axis=3)
        out[l*n:(l+1)*n,:s,:s]=np.clip(np.rint(lev),0,255).astype(np.uint8)
    return out


def _atlas_dims(nlayers,max_tex):
    """2D 图集的方阵布局：每边 cols 个 16x16 图块，cols 取不小于 sqrt(nlayers) 的最小 2 的幂（便于位运算）。
    返回 (cols, shift, size)，图集像素尺寸为 size x size；超过显卡 2D 纹理边长上限就明确报错。"""
    n=int(nlayers)
    if n<1:raise ValueError('贴图图块数必须 >=1：%r'%(nlayers,))
    cols=1
    while cols*cols<n:cols<<=1
    size=cols*16
    if size>int(max_tex):
        raise ValueError('方块贴图 2D 图集需要 %d 个 16x16 图块，最小图集 %dx%d 超过显卡 2D 纹理上限 %d'%(n,size,size,int(max_tex)))
    return cols,cols.bit_length()-1,size

def _pack_atlas2d(layers,cols):
    """(总图块数,16,16,4) 的 RGBA8 mip 层数组 → (cols*16,cols*16,4) 的 2D 图集。
    图块号 L 放在第 (L>>shift) 行、第 (L&(cols-1)) 列（从 0 起），图块内坐标不变；没用到的槽留 0。
    排列方向必须和着色器里的 ((layer&(TEXCOLS-1))*16+x,(layer>>TEXSHIFT)*16+y) 完全一致。"""
    layers=np.asarray(layers)
    if layers.ndim!=4 or layers.shape[1:]!=(16,16,4):
        raise ValueError('mip 层数组形状 %r 不对：应为 (图块数,16,16,4)'%(layers.shape,))
    cols=int(cols)
    if cols<1 or (cols&(cols-1)):raise ValueError('图集每行图块数 %r 必须是 2 的幂'%(cols,))
    L=int(layers.shape[0])
    if L>cols*cols:raise ValueError('mip 图块数 %d 超过图集容量 %d（cols=%d）'%(L,cols*cols,cols))
    slot=np.zeros((cols*cols,16,16,4),np.uint8)
    if L:slot[:L]=layers
    atlas=slot.reshape(cols,cols,16,16,4).transpose(0,2,1,3,4).reshape(cols*16,cols*16,4)
    return np.ascontiguousarray(atlas)


def _m4_tex_bytes(m4):
    """(mx,my,mz) uint64 掩码 → RG32UI 纹理字节：宽固定 1024，行=ceil(n/1024)，行主序与 m4 线性索引一致。"""
    a=np.ascontiguousarray(m4,dtype=np.uint64)
    n=int(a.size)
    rows=max(1,(n+1023)//1024)
    arr=np.zeros((rows*1024,2),np.uint32)
    flat=a.reshape(-1,order='C')
    arr[:n,0]=(flat & np.uint64(0xffffffff)).astype(np.uint32)
    arr[:n,1]=(flat >> np.uint64(32)).astype(np.uint32)
    return arr.reshape(rows,1024,2).tobytes(),rows


class BoundLopeGL:
    """兔跳引擎。ctx 是已建好的 moderngl 上下文：compute 后端 require=430，fragment 后端 require=410。"""

    def __init__(s,ctx,W3D,LIGHT,BLIGHT,MACRO,TEXS,TEXA,S_FACE,sdf=True,pyr=False,skip16=True,stat=False,BID=None,BTAB=None,IID=None,MINS=None,MODELS=None,PAL=None,
                 DYNV=None,ENT=None,rw=None,rh=None,wg=None,mip=True,view_dist=FARFOG,shader_dir=None,backend=None):
        W3D=np.asarray(W3D)
        s.ws=_check_ws(W3D.shape);s.ps=_pad_dims(s.ws)
        s.view_dist=float(view_dist)
        if not (1.0<=s.view_dist<=_WORLD_MAX):raise ValueError('视距 %r 不合法：要在 1..%d 之间'%(view_dist,_WORLD_MAX))
        s.backend=str(backend or _default_backend()).lower()
        if s.backend not in ('compute','fragment'):raise ValueError('后端只能是 compute 或 fragment，收到 %r'%(backend,))
        s.target=_platform_target()
        s.shader_dir=_resolve_shader_dir(shader_dir)
        s.rw=int(rw) if rw is not None else RW;s.rh=int(rh) if rh is not None else RH      # 渲染分辨率：默认 480x300，可按实例覆盖
        if s.rw<1 or s.rh<1:raise ValueError('渲染分辨率 %dx%d 不合法'%(s.rw,s.rh))
        if s.backend=='compute' and (s.rw<8 or s.rh<4 or s.rw%8 or s.rh%4):
            raise ValueError('compute 后端渲染分辨率 %dx%d 不合法：宽要能被 8 整除、高要能被 4 整除（工作组 8x4）'%(s.rw,s.rh))
        s.ntx=(s.rw+7)//8;s.ntiles=s.ntx*((s.rh+3)//4)         # v1.3 持久线程：整屏 8x4 tile 总数、每行 tile 数（fragment 后端仅兼容保留）
        s.wg=int(wg) if wg else 256                            # 持久工作组数：固定发射这么多组，循环抢 tile
        s.batch=None                                           # 每次抢多少 tile；None=按分辨率自动，测试可覆盖
        s.ctx=ctx
        s.sdf_on=bool(sdf);s.pyr_on=bool(pyr) and s.sdf_on     # 金字塔依赖距离场，没场就没层
        s.skip16=bool(skip16);s.stat=bool(stat);s.mip=1 if mip else 0     # 贴图 mipmap 开关：1=开（默认）0=关（与旧版逐位一致）
        s.ins_on=IID is not None and bool(np.asarray(IID).size) and int(np.asarray(IID).max())>0   # 有实例才编实例分支
        s.dynv=DYNV or {}                                     # look → {朝向: (z偏移,调色板行,k,三轴世界尺寸)}
        s.dyn_on=bool(s.dynv)                                 # 没有 look 就整段动态分支都不编
        if s.backend=='fragment':
            if s.ins_on:raise NotImplementedError('fragment 后端（macOS GL 4.1）首版只支持静态世界核心，暂不支持静态模型实例（IID）；请在 Windows/Linux compute 后端运行带实例的场景')
            if s.dyn_on or ENT:raise NotImplementedError('fragment 后端（macOS GL 4.1）首版只支持静态世界核心，暂不支持动态实例/动态体素；请在 Windows/Linux compute 后端运行')
            if s.stat:
                print('[BoundLopeGL] 提示：fragment 后端首版不支持 --stat 计数，已关闭',flush=True);s.stat=False
        px,py,pz=s.ps;mx,my,mz=px//4,py//4,pz//4;gx,gy,gz=px//16,py//16,pz//16
        rgba=np.ascontiguousarray(np.concatenate((TEXS,TEXA[...,None]),axis=3),dtype='u1')
        if rgba.ndim!=4 or rgba.shape[1:]!=(16,16,4):
            raise ValueError('TEXS/TEXA 形状不对：应为 (层数,16,16,3)/(层数,16,16)，实际 %r / %r'%(np.asarray(TEXS).shape,np.asarray(TEXA).shape))
        s.texn=int(rgba.shape[0])                            # 基础图块数：mip 低层接在后面，图块号=原层+lod*texn
        if s.texn<1:raise ValueError('方块贴图至少要有 1 层基础贴图')
        maxtex=int((getattr(ctx,'info',{}) or {}).get('GL_MAX_TEXTURE_SIZE',16384))
        s.texcols,s.texshift,s.texsize=_atlas_dims(s.texn*5,maxtex)   # 全部走 2D 图集，不再受纹理数组 2048 层限制
        if s.backend=='compute':
            s.prog=ctx.compute_shader(_build_src('compute',s.ins_on,s.dyn_on,s.rw,s.rh,ws=s.ws,ps=s.ps,view_dist=s.view_dist,texcols=s.texcols,shader_dir=s.shader_dir))
        else:
            vs=_read_shader('fragment','present_vs',s.shader_dir)
            fs=_build_src('fragment',s.ins_on,s.dyn_on,s.rw,s.rh,ws=s.ws,ps=s.ps,view_dist=s.view_dist,texcols=s.texcols,shader_dir=s.shader_dir)
            s.prog=ctx.program(vertex_shader=vs,fragment_shader=fs)
        s.tex=ctx.texture((s.texsize,s.texsize),4,_pack_atlas2d(_mip_layers(rgba),s.texcols),dtype='u1')   # 16→8→4→2→1 五级手工金字塔
        s.sface=ctx.texture((16,16),4,
            np.ascontiguousarray(np.concatenate((S_FACE,np.full((16,16,1),255,dtype=np.uint8)),axis=2),dtype='u1'),dtype='u1')
        def _chk(a,nm):
            a=np.asarray(a)
            if a.shape!=s.ws:raise ValueError('%s 的尺寸 %r 跟世界尺寸 %r 对不上'%(nm,a.shape,s.ws))
            return a
        w3=_w3_16(_chk(W3D,'W3D'))
        li=np.ascontiguousarray(_chk(LIGHT,'LIGHT'),dtype=np.uint8);bl=np.ascontiguousarray(_chk(BLIGHT,'BLIGHT'),dtype=np.uint8)
        bid=np.zeros(s.ws,np.uint16) if BID is None else np.ascontiguousarray(_chk(BID,'BID'),dtype=np.uint16)
        iid=np.zeros(s.ws,np.uint16) if IID is None else np.ascontiguousarray(_chk(IID,'IID'),dtype=np.uint16)
        mac=np.asarray(MACRO)
        if mac.shape!=(gx,gy,gz):raise ValueError('MACRO 的尺寸 %r 跟世界 %r 的粗盒表 %r 对不上（用 build_macro 生成）'%(mac.shape,s.ws,(gx,gy,gz)))
        mac=np.ascontiguousarray(mac,dtype=np.int32)
        s.w3dp=_pad_arr(w3,s.ps,0);s.lightp=_pad_arr(li,s.ps,0);s.blightp=_pad_arr(bl,s.ps,0)
        s.bidp=_pad_arr(bid,s.ps,0);s.iidp=_pad_arr(iid,s.ps,0)
        s.w3d=ctx.texture3d((pz,py,px),1,s.w3dp,dtype='u2')          # 方块 id 用 R16UI，最大 2048
        s.bid=ctx.texture3d((pz,py,px),1,s.bidp,dtype='u2')          # 每格属于哪个自定义方块，0=普通格
        btab=np.zeros((1,1,4),np.float32) if BTAB is None else np.ascontiguousarray(BTAB,dtype=np.float32)
        if btab.ndim!=3:btab=btab.reshape(1,-1,4)
        s.btab=ctx.texture((btab.shape[1],btab.shape[0]),4,btab,dtype='f4')   # 方块表：(宽, 高)，每块两个纹素：原点 / 边长
        s.iid=ctx.texture3d((pz,py,px),1,s.iidp,dtype='u2')
        s.minsn=np.zeros((1,4),np.float32) if MINS is None else np.ascontiguousarray(MINS,dtype=np.float32)
        if s.minsn.ndim!=3:s.minsn=s.minsn.reshape(1,-1,4)
        s.mins=ctx.texture((s.minsn.shape[1],s.minsn.shape[0]),4,s.minsn,dtype='f4')    # 实例表，(宽, 高)，每实例 4 个纹素
        s.modn=np.zeros((1,1,1),np.uint8) if MODELS is None else np.ascontiguousarray(MODELS,dtype=np.uint8)
        s.models=ctx.texture3d((s.modn.shape[2],s.modn.shape[1],s.modn.shape[0]),1,s.modn,dtype='u1')   # 模型沿 z 堆叠
        s.paln=np.zeros((1,256,4),np.uint8) if PAL is None else np.ascontiguousarray(PAL,dtype=np.uint8)
        s.pal=ctx.texture((256,s.paln.shape[0]),4,s.paln,dtype='u1')
        s.dynmax=32                                          # 一帧最多 32 个动态实例：表才 3KB
        s.dynbuf=np.zeros((6*s.dynmax,4),np.float32)          # 每实例 6 个纹素（AABB+k / AABB边长+z偏移 / 调色板行+模型边长 / 旋转矩阵3个），宽度 192
        s.dins=ctx.texture((6*s.dynmax,1),4,s.dynbuf,dtype='f4')
        s.ents=[];s.beh={}                                   # 活着的动态实例；行为包里定义的模板
        s.t=0.0
        for e in (ENT or []):s.beh[e.get('name')]=e
        s.nins=int(s.iidp.max()) if s.iidp.size else 0
        s.occ=(s.w3dp!=0)|(s.iidp!=0)                       # 占据图（补齐尺寸）：地形和实例都算实体
        s.light=ctx.texture3d((pz,py,px),1,s.lightp,dtype='u1')
        s.blight=ctx.texture3d((pz,py,px),1,s.blightp,dtype='u1')
        s.macro=ctx.texture3d((gz,gy,gx),1,mac,dtype='i4')
        s.sdf=_sdf_full(s.occ) if s.sdf_on else np.zeros(s.ps,np.float32)   # 距离场按占据图算：实例也是实体
        s.wprev=s.w3dp.copy()                       # 上一版方块表，sync 时逐格比出改了哪几格
        s.sdftex=ctx.texture3d((pz,py,px),1,np.clip(s.sdf*(255.0/_SDF_CAP),0,255).astype(np.uint8),dtype='u1')
        s.pyr4,s.pyr16=_pyr_build(s.sdf) if s.pyr_on else (np.zeros((mx,my,mz),np.float32),np.zeros((gx,gy,gz),np.float32))
        s.pyr4tex=_pyr_tex(ctx,s.pyr4);s.pyr16tex=_pyr_tex(ctx,s.pyr16)   # 必须 u1=R8UI，默认建会变成 R8_UNORM
        s.m4=np.zeros((mx,my,mz),dtype=np.uint64)
        s.m4[:]=_pack_m4(s.occ)
        if s.backend=='compute':
            s.buf_m4=ctx.buffer(reserve=mx*my*mz*8,dynamic=True)              # 4³ 位掩码，全进 L2
            s.buf_m4.bind_to_storage_buffer(1)
            s.buf_m4.write(s.m4)
            s.buf_stat=ctx.buffer(np.zeros(8,dtype='u4').tobytes())           # 只在 stat 打开时被写
            s.buf_stat.bind_to_storage_buffer(2)
            s.buf_work=ctx.buffer(np.zeros(4,dtype='u4').tobytes())           # v1.3 持久线程队列：work[0]=tile 计数 work[1]=收工计数，着色器每帧自己清零
            s.buf_work.bind_to_storage_buffer(3)
            s.m4tex=None
        else:
            s.buf_m4=s.buf_stat=s.buf_work=None
            data,rows=_m4_tex_bytes(s.m4)
            s.m4tex=ctx.texture((1024,rows),2,data,dtype='u4')
            s.m4tex.filter=(moderngl.NEAREST,moderngl.NEAREST)
        s._statn=0;s._statdone=False
        for t in (s.tex,s.sface,s.w3d,s.bid,s.btab,s.iid,s.mins,s.models,s.pal,s.dins,s.light,s.blight,s.sdftex,s.pyr4tex,s.pyr16tex):t.filter=(moderngl.NEAREST,moderngl.NEAREST)
        s.img=ctx.texture((s.rw,s.rh),4)          # 输出：rgb=颜色 a=tmin/view_dist。不能同时当 fbo 附件又当 image 写
        s.img.filter=(moderngl.NEAREST,moderngl.NEAREST)
        if s.backend=='fragment':
            s.fbo=ctx.framebuffer(color_attachments=[s.img])
            s.vao=ctx.vertex_array(s.prog,[])
        else:
            s.fbo=None;s.vao=None
        s._bind_static_uniforms()
        s.sheepbuf=np.zeros((32,4),dtype='f4')
        s.raw=np.empty(s.rh*s.rw*4,dtype=np.uint8)      # read_into 的落点，复用不重新分配
        s.raw4=s.raw.reshape(s.rh,s.rw,4)
        s.out=np.empty((s.rw,s.rh,3),dtype=np.uint8)
        s.dep=np.empty((s.rw,s.rh),dtype=np.float32)
        s._depscale=0.3137255 if abs(s.view_dist-80.0)<1e-9 else s.view_dist/255.0   # 默认 80 保留旧版精确常数

    def _bind_static_uniforms(s):
        _uni(s.prog,'u_w3d',0);_uni(s.prog,'u_light',1);_uni(s.prog,'u_blight',2);_uni(s.prog,'u_macro',3)
        _uni(s.prog,'u_tex',4);_uni(s.prog,'u_sface',5);_uni(s.prog,'u_sdf',6);_uni(s.prog,'u_pyr4',7);_uni(s.prog,'u_pyr16',8);_uni(s.prog,'u_bid',9);_uni(s.prog,'u_btab',10)
        _uni(s.prog,'u_iid',11);_uni(s.prog,'u_mins',12);_uni(s.prog,'u_models',13);_uni(s.prog,'u_pal',14);_uni(s.prog,'u_insn',s.nins)
        _uni(s.prog,'u_dins',15);_uni(s.prog,'u_dn',0)
        _uni(s.prog,'u_txn',s.texn);_uni(s.prog,'u_mip',s.mip)
        if s.backend=='fragment':_uni(s.prog,'u_m4',11)      # 静态核心只用 0..10，m4 放 11 不冲突

    def reload_shaders(s):
        """重新读 shader/ 下的平台文件并编译；失败时旧 program 保持不动（抛异常给调用方）。"""
        if s.backend=='compute':
            new=s.ctx.compute_shader(_build_src('compute',s.ins_on,s.dyn_on,s.rw,s.rh,ws=s.ws,ps=s.ps,view_dist=s.view_dist,texcols=s.texcols,shader_dir=s.shader_dir))
            old=s.prog;s.prog=new;s._bind_static_uniforms()
            try:old.release()
            except Exception:pass
        else:
            vs=_read_shader('fragment','present_vs',s.shader_dir)
            fs=_build_src('fragment',s.ins_on,s.dyn_on,s.rw,s.rh,ws=s.ws,ps=s.ps,view_dist=s.view_dist,texcols=s.texcols,shader_dir=s.shader_dir)
            new=s.ctx.program(vertex_shader=vs,fragment_shader=fs)
            old=s.prog;oldvao=s.vao
            s.prog=new;s.vao=s.ctx.vertex_array(s.prog,[]);s._bind_static_uniforms()
            if oldvao is not None:
                try:oldvao.release()
                except Exception:pass
            try:old.release()
            except Exception:pass
        return True

    def sync(s,W3D,LIGHT,BLIGHT,MACRO,BID=None,BTAB=None,IID=None):     # 只在世界真变了才调；纹理已是 (z,y,x) 布局，零转置直接写
        def _chk(a,nm):
            a=np.asarray(a)
            if a.shape!=s.ws:raise ValueError('%s 的尺寸 %r 跟世界尺寸 %r 对不上'%(nm,a.shape,s.ws))
            return a
        w3=np.ascontiguousarray(_pad_arr(_w3_16(_chk(W3D,'W3D')),s.ps,0))
        li=np.ascontiguousarray(_pad_arr(_chk(LIGHT,'LIGHT').astype(np.uint8),s.ps,0))
        bl=np.ascontiguousarray(_pad_arr(_chk(BLIGHT,'BLIGHT').astype(np.uint8),s.ps,0))
        mac=np.asarray(MACRO);gx,gy,gz=s.ps[0]//16,s.ps[1]//16,s.ps[2]//16
        if mac.shape!=(gx,gy,gz):raise ValueError('MACRO 的尺寸 %r 跟世界 %r 的粗盒表 %r 对不上（用 build_macro 生成）'%(mac.shape,s.ws,(gx,gy,gz)))
        s.w3dp=w3;s.lightp=li;s.blightp=bl
        s.w3d.write(w3);s.light.write(li);s.blight.write(bl);s.macro.write(np.ascontiguousarray(mac,dtype=np.int32))
        if BID is not None:
            b=np.ascontiguousarray(_pad_arr(_chk(BID,'BID').astype(np.uint16),s.ps,0));s.bidp=b;s.bid.write(b)
        if BTAB is not None:
            t2=np.ascontiguousarray(BTAB,dtype=np.float32)
            s.btab.write(t2 if t2.ndim==3 else t2.reshape(1,-1,4))
        if IID is not None:                 # 实例一般是静态的，改了整体重灌一次；顺带刷新 u_insn
            if not s.ins_on:raise ValueError('这个引擎建的时候没有实例，着色器里没编实例分支；要加实例请重新 make_engine')
            ii=np.ascontiguousarray(_pad_arr(_chk(IID,'IID').astype(np.uint16),s.ps,0));s.iidp=ii;s.iid.write(ii)
            s.nins=int(ii.max()) if ii.size else 0;_uni(s.prog,'u_insn',s.nins)
        s.occ=(s.w3dp!=0)|(s.iidp!=0)
        s.m4[:]=_pack_m4(s.occ)
        if s.backend=='compute':s.buf_m4.write(s.m4)
        else:
            data,rows=_m4_tex_bytes(s.m4)
            s.m4tex.write(data)
        if s.sdf_on:                        # 只修动点附近的距离场；改太多就直接全图重算
            ch=np.nonzero(s.w3dp!=s.wprev)
            n=len(ch[0])
            if n or IID is not None:
                if n<=8 and s.nins==0:      # 有实例时补丁会漏掉实例的遮挡，直接全图重算，反正实例不会每帧动
                    for i in range(n):_sdf_patch(s.occ,s.sdf,int(ch[0][i]),int(ch[1][i]),int(ch[2][i]),_SDF_CAP)
                else:
                    s.sdf[:]=_sdf_full(s.occ,_SDF_CAP)
                s.wprev[:]=s.w3dp
                s.sdftex.write(np.clip(s.sdf*(255.0/_SDF_CAP),0,255).astype(np.uint8))
                if s.pyr_on:                # 粗层跟着细层重建
                    s.pyr4,s.pyr16=_pyr_build(s.sdf)
                    s.pyr4tex.write(np.clip(s.pyr4*(255.0/_SDF_CAP),0,255).astype(np.uint8))
                    s.pyr16tex.write(np.clip(s.pyr16*(255.0/_SDF_CAP),0,255).astype(np.uint8))
        else:
            s.wprev[:]=s.w3dp

    def render(s,cam,yaw,pitch,OX,OZ,LD,sheep,ao,skip,fl,dyn=None):
        p=s.prog
        if s.stat:                          # 前三帧开计数，第四帧读回来算平均跨格数
            if s._statn<3:
                p['u_stat']=1;s._statn+=1
            else:
                p['u_stat']=0
                if not s._statdone:
                    v=np.frombuffer(s.buf_stat.read(),dtype=np.uint32).copy()
                    s.buf_stat.write(np.zeros(8,dtype='u4').tobytes())
                    h=v[0]/max(int(v[1]),1);sk=v[2]/max(int(v[3]),1);tot=int(v[1])+int(v[3])
                    print('STAT 命中 %d 条 平均 %.2f 格 | 天空 %d 条 平均 %.2f 格 | 命中率 %.1f%% | 全屏平均 %.2f 格'%(
                        int(v[1]),h,int(v[3]),sk,100.0*int(v[1])/max(tot,1),(int(v[0])+int(v[2]))/max(tot,1)),flush=True)
                    s._statdone=True
        if s.backend=='compute':
            s.buf_m4.bind_to_storage_buffer(1);s.buf_stat.bind_to_storage_buffer(2);s.buf_work.bind_to_storage_buffer(3)
            s.w3d.use(0);s.light.use(1);s.blight.use(2);s.macro.use(3);s.tex.use(4);s.sface.use(5);s.sdftex.use(6);s.pyr4tex.use(7);s.pyr16tex.use(8);s.bid.use(9);s.btab.use(10)
        else:
            s.w3d.use(0);s.light.use(1);s.blight.use(2);s.macro.use(3);s.tex.use(4);s.sface.use(5);s.sdftex.use(6);s.pyr4tex.use(7);s.pyr16tex.use(8);s.bid.use(9);s.btab.use(10);s.m4tex.use(11)
        ents=s.ents if dyn is None else dyn      # dyn=None：用行为包驱动的那批；给了列表就这一帧完全听列表的
        n=0
        if s.dyn_on:
            buf=s.dynbuf
            for e in ents:
                if n>=s.dynmax:break
                if isinstance(e,dict):look=e.get('look');pos=e.get('pos');rot=e.get('rot',0)
                else:look=e[0];pos=e[1:4];rot=(e[4] if len(e)>4 else 0)
                v=s.dynv.get(look)
                if not v or pos is None:continue        # 名字写错就当没这个实例：少画一个，别整帧炸
                ry,rp,rr=_rot_parse(rot)
                px,py,pz=float(pos[0]),float(pos[1]),float(pos[2])
                if abs(rp)<1e-9 and abs(rr)<1e-9 and abs(ry/90.0-round(ry/90.0))<1e-9:
                    t=v.get(int(round(ry/90.0))%4*90)   # 恰好 90° 整数倍：snap 到预烘朝向，走老路，逐像素不变
                    if t is None:continue              # 这个 look 只烘了部分朝向，缺的那档就不画
                    zo,pw,kk,sx,sy,sz=t
                    buf[6*n+0]=(px,py,pz,kk)
                    buf[6*n+1]=(sx,sy,sz,zo)
                    buf[6*n+2]=(pw,sx,sy,sz)
                    buf[6*n+3]=(1.0,0.0,0.0,0.0)       # R=单位阵，标志 0
                    buf[6*n+4]=(1.0,0.0,0.0,0.0)
                    buf[6*n+5]=(1.0,0.0,0.0,0.0)
                else:
                    t=v.get(0)                          # 任意轴：用 0° 那份烘好的体素，旋转交给着色器
                    if t is None:continue              # look 没烘 0° 朝向就画不了自由旋转
                    zo,pw,kk,sx,sy,sz=t
                    m=_rot_mat(ry,rp,rr)
                    hx,hy,hz=sx*0.5,sy*0.5,sz*0.5
                    ax=abs(m[0])*hx+abs(m[1])*hy+abs(m[2])*hz   # 旋转后 AABB 半边长 = |M|·半边长（精确）
                    ay=abs(m[3])*hx+abs(m[4])*hy+abs(m[5])*hz
                    az=abs(m[6])*hx+abs(m[7])*hy+abs(m[8])*hz
                    buf[6*n+0]=(px+hx-ax,py+hy-ay,pz+hz-az,kk)  # pos 仍是"不转时的最小角"，绕模型自身中心转
                    buf[6*n+1]=(2.0*ax,2.0*ay,2.0*az,zo)
                    buf[6*n+2]=(pw,sx,sy,sz)
                    buf[6*n+3]=(m[0],m[3],m[6],m[1])   # 存 R=Mᵀ（世界→模型），行主序
                    buf[6*n+4]=(m[4],m[7],m[2],m[5])
                    buf[6*n+5]=(m[8],1.0,0.0,0.0)      # 标志 1
                n+=1
            s.dn=n
            s.dins.write(buf.tobytes())               # 3KB，每帧整块重写比算脏区省事
            _uni(p,'u_dn',n)
        if s.backend=='compute':
            if s.nins or n:
                s.iid.use(11);s.mins.use(12);s.models.use(13);s.pal.use(14)   # 没实例就不占纹理单元，省掉绑定
            if n:s.dins.use(15)
        _uni(p,'u_cam',(float(cam[0]),float(cam[1]),float(cam[2])))
        _uni(p,'u_yaw',float(yaw));_uni(p,'u_pitch',float(pitch));_uni(p,'u_fl',float(fl))
        _uni(p,'u_off',(int(OX),int(OZ)))
        _uni(p,'u_ld',(float(LD[0]),float(LD[1]),float(LD[2])))
        _uni(p,'u_ao',int(ao));_uni(p,'u_skip',int(skip));_uni(p,'u_mip',s.mip)
        _uni(p,'u_sdfon',int(s.sdf_on));_uni(p,'u_pyron',int(s.pyr_on))
        n=len(sheep)
        if n>32:n=32
        _uni(p,'u_nsh',n)
        s.sheepbuf[:]=0.0
        for i in range(n):
            shx,shy,shz,shyaw=sheep[i]
            s.sheepbuf[i]=(shx,shy,shz,shyaw)
        try:p['u_sh'].write(s.sheepbuf.tobytes())
        except KeyError:pass
        if s.backend=='compute':
            _uni(p,'u_ntiles',s.ntiles);_uni(p,'u_ntx',s.ntx);_uni(p,'u_wg',s.wg)
            _uni(p,'u_batch',s.batch if s.batch else max(1,min(64,s.ntiles//(s.wg*32))))
            s.img.bind_to_image(0,read=False,write=True)      # 持久工作组：固定 s.wg 组循环抢 tile，不再每 tile 起一组
            p.run(s.wg,1,1)
            s.ctx.memory_barrier()                            # 后面当纹理采样时，写必须已经落地
            s.img.bind_to_image(0,read=True,write=False)
        else:
            s.fbo.use()
            s.ctx.viewport=(0,0,s.rw,s.rh)
            s.vao.render(moderngl.TRIANGLES,vertices=3)

    # ---------- 动态实例：长相来自资源包，动作来自行为包，这里只负责把它们对上号 ----------
    def spawn(s,name,pos=None,rot=None,motion=None,spin=None):
        """造一个动态实例。name 可以是行为包里的实体名，也可以直接是资源包里的 look 名。
        返回句柄（就是 s.ents 的下标）。超过 32 个直接报错——一帧的表就这么大。"""
        if len(s.ents)>=s.dynmax:raise ValueError('动态实例最多 %d 个'%s.dynmax)
        d=s.beh.get(name) or {}
        look=d.get('look') or (name if name in s.dynv else None)
        if look not in s.dynv:
            raise ValueError('没有这个动态实例 %r：行为包里没定义，资源包里也没有同名 look'%name)
        p=pos if pos is not None else d.get('spawn')
        p=[float(v) for v in (p or tuple(v/2.0 for v in s.ws))]
        r=_rot_parse(rot if rot is not None else d.get('facing',0))
        m=motion if motion is not None else (d.get('motion') or {'type':'static'})
        sp=_rot_parse(spin if spin is not None else d.get('spin',0.0))
        e={'look':look,'pos':list(p),'home':list(p),'rot':list(r),'rot0':list(r),
           'motion':dict(m),'spin':sp,'t0':s.t}
        s.ents.append(e)
        return len(s.ents)-1

    def dyn_tick(s,dt):
        """按行为包往前走一步。只改 CPU 上几十个浮点数：位置可以是小数，朝向也是连续的角度。
        spin 一个数 = 绕竖轴每秒多少度；[wy,wp,wr] = 三个轴各自的角速度（度/秒），任意轴连续转。"""
        s.t+=float(dt)
        for e in s.ents:
            m=e['motion'];tp=(m.get('type') or 'static');tt=s.t-e['t0'];h=e['home'];p=e['pos']
            if tp=='bob':
                p[1]=h[1]+float(m.get('amp',0.6))*math.sin(6.283185307179586*float(m.get('speed',1.0))*tt+float(m.get('phase',0.0)))
            elif tp=='orbit':
                c=m.get('center') or h;rr=float(m.get('radius',4.0))
                a=math.radians(float(m.get('phase',0.0))+float(m.get('speed',60.0))*tt)
                p[0]=float(c[0])+rr*math.cos(a);p[1]=float(c[1])+float(m.get('dy',0.0));p[2]=float(c[2])+rr*math.sin(a)
            sp=e['spin']
            if sp[0] or sp[1] or sp[2]:
                for j in range(3):
                    if sp[j]:e['rot'][j]=(e['rot0'][j]+tt*sp[j])%360.0

    def dyn_set(s,i,pos=None,rot=None):
        """手动改一个实例：绕过行为包自己推算位置/朝向（你自己写 AI 就靠这个）。
        rot 一个数 = 绕竖轴；[yaw,pitch,roll] = 任意轴，单位都是度。"""
        e=s.ents[int(i)]
        if pos is not None:
            p=[float(v) for v in pos];e['pos']=p;e['home']=list(p)
        if rot is not None:e['rot']=_rot_parse(rot);e['rot0']=list(e['rot'])

    def dyn_clear(s):
        s.ents.clear()

    def read(s):                            # 取回像素：out 是 (rw,rh,3)，dep 是每像素命中距离
        s.img.read_into(s.raw)              # 注意 GL 原点在左下，行 0 是画面底部
        np.copyto(s.out,s.raw4[:,:,:3].transpose(1,0,2))
        s.dep[:]=s.raw4[:,:,3].T
        s.dep*=s._depscale                  # 默认 80/255；自定义视距按 view_dist/255 解码
        return s.out

    def release(s):
        for n in ('prog','tex','sface','w3d','bid','btab','iid','mins','models','pal','dins','light','blight','macro','sdftex','pyr4tex','pyr16tex','buf_m4','buf_stat','buf_work','m4tex','vao','fbo','img'):
            o=getattr(s,n,None)
            if o is not None:
                try:o.release()
                except Exception:pass


# ================= 外部数据层：改地形/换贴图靠改文件，不靠改代码 =================
# 上面的引擎本体一行没动，这一层只干一件事：把"人写的素材"翻成引擎要的那几个数组。
#   scene.json   世界来源、相机、太阳、开关
#   blocks.json  方块表：id / 名字 / 六面贴图 / 颜色 / 发光等级
#   tex/*.png    贴图，尺寸随意，进来统一缩到 16x16（最近邻，不糊）
# 用法：
#   b=load_scene('scenes/demo');eng=make_engine(ctx,b)
#   c=b['camera'];r=b['render']
#   eng.render(c['pos'],c['yaw'],c['pitch'],0,0,b['sun'],[],r['ao'],r['skip16'],r['fl'])

import os,json

_PALETTE=[(127,127,127),(96,160,64),(140,116,92),(168,168,168),(206,196,124),(178,92,72),(92,124,190),(110,196,196)]
_ERR_SIZE='%s 的尺寸 %r 跟世界尺寸 %r 对不上；世界尺寸由场景 world.size 或 .npy 形状决定（三轴 1..1024）'

def build_macro(W3D,extra=None):          # 16³ 粗盒占用表（按补齐到 16 倍数的内部尺寸生成）
    W3D=np.asarray(W3D);ws=_check_ws(W3D.shape);ps=_pad_dims(ws)
    a=(W3D!=0) if extra is None else ((W3D!=0)|(np.asarray(extra)!=0))
    if a.shape!=ws:raise ValueError(_ERR_SIZE%('extra',a.shape,ws))
    a=_pad_arr(a.astype(bool),ps,False)
    return a.reshape(ps[0]//16,16,ps[1]//16,16,ps[2]//16,16).any(axis=(1,3,5)).astype(np.int32)

def _png(path,size=16):        # 读成 (h,w,4) uint8；size=None 就保留原尺寸
    try:from PIL import Image
    except Exception:raise RuntimeError('读 PNG 要 Pillow：pip install pillow')
    im=Image.open(path).convert('RGBA')
    if size and im.size!=(size,size):im=im.resize((size,size),Image.NEAREST)
    return np.asarray(im,dtype=np.uint8)

def load_atlas(base,blocks=None):
    """blocks.json + PNG → TEXS/TEXA/S_FACE。
    层号 id*6+f，f 的顺序按着色器实际采样的顺序来：0=+X、1=-X、2=+Y(顶)、3=-Y(底)、4=+Z、5=-Z。
    每面可用 +x/-x/+y/-y/+z/-z 单独指定；没写按旧字段兜底：+y→top、-y→bottom、四个侧面→side，
    再退回 tex，最后用 color。旧的三面 blocks.json 不用改。"""
    if blocks is None:
        p=os.path.join(base,'blocks.json')
        blocks=json.load(open(p,encoding='utf-8-sig')) if os.path.exists(p) else {}
    lst=blocks.get('blocks',[]) if isinstance(blocks,dict) else blocks
    tab={}
    for i,e in enumerate(lst):
        bid=int(e.get('id',i+1))
        if bid<0 or bid>_BLOCK_ID_MAX:
            raise ValueError('blocks.json 里的方块 id %r 超出范围 0..%d'%(bid,_BLOCK_ID_MAX))
        tab[bid]=e
    nid=(max(tab)+1) if tab else 1
    TEXS=np.zeros((nid*6,16,16,3),np.uint8);TEXA=np.zeros((nid*6,16,16),np.uint8)   # id 0 = 空气，整层留透明
    emis={};names={}
    for bid,e in sorted(tab.items()):
        names[bid]=e.get('name','block%d'%bid)
        if int(e.get('light',0))>0:emis[bid]=int(e['light'])
        col=tuple(e.get('color') or _PALETTE[bid%len(_PALETTE)])
        for f,(key,old) in enumerate(zip(('+x','-x','+y','-y','+z','-z'),('side','side','top','bottom','side','side'))):   # 顺序别动：跟 tface 对齐
            src=e.get(key) or e.get(old) or e.get('tex')
            if src:
                a=_png(os.path.join(base,src))
                TEXS[bid*6+f]=a[:,:,:3];TEXA[bid*6+f]=a[:,:,3]
            else:
                TEXS[bid*6+f]=col;TEXA[bid*6+f]=255
    sf=blocks.get('face') if isinstance(blocks,dict) else None
    S_FACE=_png(os.path.join(base,sf))[:,:,:3] if sf else np.full((16,16,3),235,np.uint8)
    return TEXS,TEXA,S_FACE,emis,names

_SMAX=32.0                   # 单块任一边长的上限（格）：再大还不如直接用模型实例

def load_sizes(base,blocks=None):
    """blocks.json 的 size 字段 → {方块id: (sx,sy,sz)}，浮点，三轴可以各写各的。
    size 写一个数就是三轴一样，写 [x,y,z] 就分开；没写的、写坏的、<=0 的一律当 1（不出现在结果里）。"""
    if blocks is None:
        p=os.path.join(base,'blocks.json')
        blocks=json.load(open(p,encoding='utf-8-sig')) if os.path.exists(p) else {}
    lst=blocks.get('blocks',[]) if isinstance(blocks,dict) else blocks
    sz={}
    for i,e in enumerate(lst):
        v=e.get('size',1)
        t=list(v)+[1,1,1] if isinstance(v,(list,tuple)) else [v,v,v]
        try:t=[min(max(float(x),1e-3),_SMAX) for x in t[:3]]
        except Exception:continue
        if any(abs(x-1.0)>1e-6 for x in t):sz[int(e.get('id',i+1))]=tuple(t)
    return sz

def build_blocks(W3D,sizes=None):
    """{id: (sx,sy,sz)} → (BID, BTAB)：每格一个方块编号，另加一张浮点方块表（每块两个纹素：原点、边长）。

    块占的格子数 = ceil(边长)：边长 1.5 就占 2 格，但只画 1.5，所以四周留 0.5 的缝；边长 2 正好铺满；
    边长 0.5 画出来是半个格子的块。这就是"真正改变大小"，跟只有贴图拉伸的整数方案不是一回事。
    合并规则跟以前一样：整块同一 id、没被更大的块占掉，才合并；合不了的格子退回普通格（编号 0）。"""
    W3D=np.asarray(W3D);WX,WY,WZ=_check_ws(W3D.shape)
    BID=np.zeros(W3D.shape,np.uint16)
    if not sizes:return BID,np.zeros((1,1,4),np.float32)
    ent=[]
    for bid,s in sizes.items():
        s=(float(s[0]),float(s[1]),float(s[2])) if isinstance(s,(list,tuple)) else (float(s),)*3
        ex,ey,ez=[max(1,int(math.ceil(x-1e-6))) for x in s]
        if ex>WX or ey>WY or ez>WZ:continue
        ent.append((ex*ey*ez,int(bid),s,(ex,ey,ez)))
    ent.sort(key=lambda t:-t[0])            # 体积大的先抢，小块只能落在没被吃掉的地方
    claimed=np.zeros(W3D.shape,bool)
    tab=[];cnt=0
    for vol,bid,s,(ex,ey,ez) in ent:
        if bid==0:continue
        nx,ny,nz=WX//ex,WY//ey,WZ//ez
        if nx==0 or ny==0 or nz==0:continue
        X,Y,Z=nx*ex,ny*ey,nz*ez
        eq=(W3D[:X,:Y,:Z]==bid).reshape(nx,ex,ny,ey,nz,ez).all(axis=(1,3,5))
        free=(~claimed[:X,:Y,:Z]).reshape(nx,ex,ny,ey,nz,ez).all(axis=(1,3,5))
        ok=eq&free
        k=int(ok.sum())
        if k==0:continue
        if cnt+k>65535:raise ValueError('自定义方块太多（%d），uint16 编不下：把 size 调大一点，或者分块做世界'%(cnt+k))
        idx=np.zeros(ok.shape,np.uint16)
        idx[ok]=np.arange(1,k+1,dtype=np.uint16)+np.uint16(cnt)
        m=np.zeros(W3D.shape,np.uint16)
        m[:X,:Y,:Z]=np.repeat(np.repeat(np.repeat(idx,ex,0),ey,1),ez,2)
        sel=m>0
        BID[sel]=m[sel]
        claimed|=sel
        gx,gy,gz=np.nonzero(ok)                                    # 顺序跟上面 arange 一致（C 序）
        tab.append(np.column_stack((gx*float(ex),gy*float(ey),gz*float(ez),
                                    np.full(k,s[0]),np.full(k,s[1]),np.full(k,s[2]))).astype(np.float32))
        cnt+=k
    A=np.vstack(tab) if tab else np.zeros((0,6),np.float32);n=len(A)
    tw=1024;th=max(1,(2*n+tw-1)//tw)                     # 表铺成 1024 宽的二维图，宽高都不超显卡上限
    T=np.zeros((th,tw,4),np.float32)
    f=T.reshape(-1,4)
    if n:
        f[0:2*n:2,:3]=A[:,:3]                            # 偶数纹素：块原点
        f[1:2*n:2,:3]=A[:,3:]                            # 奇数纹素：三轴边长
    return BID,T

# ===== 模型实例：导 .vox。"任意形状的体素"就是"塞进一格的小模型"，跟"占多格的大模型"同一套机制 =====
# 模型体素边长 = 1/k 个世界格：k 等于模型边长时正好塞满一格（那就是任意形状的体素），
# k 小于边长时模型就跨好几格（那就是任意形状的物体）。着色器里没有第二个形状系统。
import struct
_VOXDEF=None
def _vox_pal_default():
    global _VOXDEF
    if _VOXDEF is None:                 # .vox 没带 RGBA 块时的兜底配色，颜色不准，但至少能画
        p=np.zeros((256,4),np.uint8);p[:,3]=255
        i=np.arange(256)
        p[:,0]=(i*37)%256;p[:,1]=(i*67+97)%256;p[:,2]=(i*113+53)%256
        _VOXDEF=p
    return _VOXDEF

def load_vox(path):
    """读 MagicaVoxel .vox → (vox uint8 (x,y,z) 调色板索引、1..255 是颜色，0 是空, pal uint8 (256,4))。
    只认 SIZE / XYZI / RGBA，别的块整块跳过；一个文件里有多个模型（PACK）只取第一个。
    坐标要换到引擎系：engine=(mv_x, mv_z, mv_y)——MagicaVoxel 是 z 朝上、引擎是 y 朝上，不换就是躺倒的。"""
    buf=open(path,'rb').read()
    if buf[:4]!=b'VOX ':raise ValueError('%s 不是 .vox：开头四个字节不是 "VOX "'%path)
    dims=None;vox=None;pal=None;i=8
    while i+12<=len(buf):
        cid=buf[i:i+4];n=int.from_bytes(buf[i+4:i+8],'little');cn=int.from_bytes(buf[i+8:i+12],'little')
        if cid==b'MAIN':i+=12;continue      # MAIN 的 children 长度就是后面这一整串，整块跳过就一个块也读不到了
        body=buf[i+12:i+12+n]
        if cid==b'SIZE' and n>=12:dims=struct.unpack('<iii',body[:12])
        elif cid==b'XYZI' and vox is None and dims:
            k=struct.unpack('<i',body[:4])[0]
            a=np.frombuffer(body[4:4+k*4],np.uint8).reshape(k,4)
            vox=np.zeros((dims[0],dims[2],dims[1]),np.uint8)
            ok=(a[:,0]<dims[0])&(a[:,1]<dims[1])&(a[:,2]<dims[2])
            b=a[ok];vox[b[:,0],b[:,2],b[:,1]]=b[:,3]
        elif cid==b'RGBA' and n>=1024:pal=np.frombuffer(body[:1024],np.uint8).reshape(256,4).copy()
        i+=12+n+cn
    if vox is None:raise ValueError('%s 里没有 XYZI 块，读不到体素'%path)
    if pal is None:pal=_vox_pal_default()
    p=np.zeros((256,4),np.uint8);p[:,3]=255
    p[1:]=pal[:255]                     # .vox 里 voxel 值是 1..255，对应 RGBA 块的第 0..254 项
    return vox,p

def _yaw90(a,k):                        # 绕竖轴转 90*k 度：在 Python 里转好再上传，比在着色器里转可靠得多
    return np.ascontiguousarray(np.rot90(a,k,axes=(0,2)))

def _rot_parse(r):
    """rot/spin 都认两种写法：一个数 = 绕竖轴的角度（老写法，兼容）；[yaw,pitch,roll] = 三个欧拉角（度）。
    任意朝向都能用这三个角表示。返回三个浮点数。"""
    if r is None:return [0.0,0.0,0.0]
    if isinstance(r,(int,float)):return [float(r),0.0,0.0]
    v=[float(x) for x in r]
    if len(v)!=3:raise ValueError('rot/spin 要么一个数（绕竖轴），要么三个数 [yaw,pitch,roll]')
    return v

def _rot_mat(y,p,r):
    """欧拉角（度）→ 3x3 旋转矩阵，行主序 9 个浮点。顺序 Ry(yaw)·Rx(pitch)·Rz(roll)。
    符号约定跟 _yaw90 的预烘一致（+90° 时局部 +x 转到世界 +z），所以 89.9° 的自由旋转跟 90° 的
    预烘看起来是连续的。矩阵每帧每实例在 CPU 算一次，着色器只做乘加，不算三角函数。"""
    cy,sy=math.cos(math.radians(y)),math.sin(math.radians(y))
    cp,sp=math.cos(math.radians(p)),math.sin(math.radians(p))
    cr,sr=math.cos(math.radians(r)),math.sin(math.radians(r))
    # Ry=[[cy,0,-sy],[0,1,0],[sy,0,cy]]  Rx=[[1,0,0],[0,cp,-sp],[0,sp,cp]]  Rz=[[cr,-sr,0],[sr,cr,0],[0,0,1]]
    return (cy*cr-sy*sp*sr, -cy*sr-sy*sp*cr, -sy*cp,
            cp*sr,           cp*cr,          -sp,
            sy*cr+cy*sp*sr, -sy*sr+cy*sp*cr,  cy*cp)

def _pal_variant(pal,tint=None,ovr=None):
    """按一个 look 改调色板：先守好 0 号（空格），再覆盖个别索引，最后整体乘 tint。返回新的 (256,4)。"""
    p=np.array(pal,copy=True)
    p[0]=(0,0,0,0)                      # 0 号是"空"，别让改色把它变成不透明
    if ovr:
        for k,v in ovr.items():
            i=int(k)
            if not 0<=i<256:raise ValueError('palette 里的索引 %r 超出 0..255'%(k,))
            a=list(v)+[255]*(4-len(v))
            p[i]=np.clip(np.array(a[:4]),0,255).astype(np.uint8)
    if tint:
        t=np.array(tint,dtype=np.float32)
        if t.size!=3:raise ValueError('tint 要给三个分量 [r,g,b]')
        if t.max()>1.0:t=t/255.0            # 写 0..255 和写 0..1 都认，最后都当乘数用
        p[:,:3]=np.clip(p[:,:3]*t,0,255).astype(np.uint8)
    return p

def build_instances(W3D,models,insts,base='.',dyn=None):
    """models + instances + 资源包里的 looks → (IID, MINS, MODELS, PAL, DYNV)。
    models    {"名字": "models/x.vox"}
    instances [{"model":"名字","pos":[x,y,z],"k":8,"rot":0}]  静态：整格摆、进世界网格、参与光照和距离场
      pos 包围盒最小角（整格）；k 每个世界格切几刀；rot 绕竖轴 90 的整数倍
    dyn       [{"look":"名字","model":"models/x.vox","k":16,"tint":[255,200,80],
                "palette":{"12":[90,140,70,255]},"rots":[0,90,180,270]}]
              动态：位置每帧从行为包/render(dyn=) 来，四个朝向先烘好。
              model 可以是 models 表里的键，也可以是与 base 相对的 .vox 路径（资源包自带模型就写路径）。
              一个 look 占一行调色板：同一个模型想换配色，多写一个 look 就行，体素只存一份。
              朝向：90° 整数倍用预烘的体素（快、跟老版逐像素相同）；任意角度（含俯仰/翻滚）用 0°
              那份体素 + 每帧上传旋转矩阵，所以 rots 里要留 0°（默认就带）。
    静态实例之间、静态实例与地形之间都不许占同一格，加载时就报错——不把重叠留到运行时去比最小 t。
    动态实例不进世界网格，所以不挡光、不进距离场，也不受这些限制。"""
    W3D=np.asarray(W3D);WX,WY,WZ=_check_ws(W3D.shape)
    IID=np.zeros(W3D.shape,np.uint16)
    models=models or {}
    cache={};pals=[];palrow={};var={};order=[]
    def resolve(ref):
        if not ref:raise ValueError('模型名/路径是空的')
        if ref in models:ref=models[ref]
        p=os.path.abspath(os.path.join(base,ref))
        if p not in cache:
            if not os.path.exists(p):raise ValueError('找不到模型文件 %s（models 表里也没有 %r 这个键）'%(p,ref))
            cache[p]=load_vox(p)
        return p
    def palrow_of(p,vk):
        kk=(p,vk)
        if kk not in palrow:
            tint,ovr=(vk if vk else (None,None))
            palrow[kk]=len(pals);pals.append(_pal_variant(cache[p][1],tint,dict(ovr) if ovr else None))
        return palrow[kk]
    def bake(p,k,rot):
        k=int(k);k=max(cache[p][0].shape) if k<=0 else max(1,k)     # k<=0：最长边塞进一格
        rot=(int(rot)//90)%4*90
        key=(p,rot,k)
        if key not in var:
            vox=cache[p][0]
            if rot:vox=_yaw90(vox,rot//90)
            dx,dy,dz=vox.shape
            cx,cy,cz=(dx+k-1)//k,(dy+k-1)//k,(dz+k-1)//k      # 占几格：往上取整，跟方块 size 一个规则
            g=np.zeros((cx*k,cy*k,cz*k),np.uint8);g[:dx,:dy,:dz]=vox   # 补 0 到整格，多出来的部分必须是空气
            var[key]=[g,k,0];order.append(key)
        return key
    use=[]
    for e in (insts or []):
        p=resolve(e.get('model'))
        use.append((p,bake(p,int(e.get('k',1)),int(e.get('rot',0))),palrow_of(p,None),e))   # 调色板行要先占好：PAL 是在这之后才拼的
    DYNV={};ROWS={}                          # look → {朝向: 烘好的键}；look → 调色板行（堆完再换成真表）
    for e in (dyn or []):
        look=e.get('look') or e.get('model')
        if not look:raise ValueError('资源包里有 look 没写名字')
        p=resolve(e.get('model') or look)
        tint=tuple(e['tint']) if e.get('tint') else None
        ovr=e.get('palette') or None
        if ovr:ovr={str(k):tuple(v) for k,v in ovr.items()}
        ROWS[look]=palrow_of(p,(tint,tuple(sorted(ovr.items())) if ovr else None))
        DYNV[look]={}
        for r in (e.get('rots') or (0,90,180,270)):
            DYNV[look][(int(r)//90)%4*90]=bake(p,int(e.get('k',0)),r)
    if not order:
        return IID,np.zeros((1,4),np.float32),np.zeros((1,1,1),np.uint8),np.zeros((1,256,4),np.uint8),DYNV
    MX=max(var[v][0].shape[0] for v in order);MY=max(var[v][0].shape[1] for v in order)
    D=sum(var[v][0].shape[2] for v in order)
    if D>1024:raise ValueError('模型沿 z 堆到 %d 层，超过 3D 纹理深度上限 1024：少用几个模型，或者把 k 调大'%D)
    MOD=np.zeros((D,MY,MX),np.uint8);z=0
    for v in order:                                     # 所有模型沿 z 堆进一张 3D 纹理，实例表里记 z 偏移
        g=var[v][0];gx,gy,gz=g.shape
        MOD[z:z+gz,:gy,:gx]=g.transpose(2,1,0)   # MOD 铺成 (z 堆叠, y, x)：必须把 g 的 (x,y,z) 转置成 (z,y,x)，按位置硬塞会把 x/z 弄反
        var[v][2]=z;z+=gz
    PAL=np.stack(pals) if pals else np.zeros((1,256,4),np.uint8)
    n=len(use);T=np.zeros((4*n,4),np.float32)
    for i,(p,key,row,e) in enumerate(use):
        g,kk,zo=var[key];gx,gy,gz=g.shape
        cx,cy,cz=gx//kk,gy//kk,gz//kk
        ox,oy,oz=[int(t) for t in e.get('pos',(0,0,0))]
        if ox<0 or oy<0 or oz<0 or ox+cx>WX or oy+cy>WY or oz+cz>WZ:
            raise ValueError('第 %d 个实例的包围盒 (%d,%d,%d)+(%d,%d,%d) 出界，世界只有 %r'%(i+1,ox,oy,oz,cx,cy,cz,(WX,WY,WZ)))
        reg=(slice(ox,ox+cx),slice(oy,oy+cy),slice(oz,oz+cz))
        if IID[reg].any():raise ValueError('第 %d 个实例跟别的实例叠了，位置 (%d,%d,%d)'%(i+1,ox,oy,oz))
        if W3D[reg].any():raise ValueError('第 %d 个实例的位置 (%d,%d,%d) 里还有地形方块：一格只能归地形或者归模型'%(i+1,ox,oy,oz))
        IID[reg]=np.uint16(i+1)
        T[4*i+0,:3]=(ox,oy,oz)                          # 4 个纹素一个实例：原点 / 占几格 / (z偏移,调色板行,k)
        T[4*i+1,:3]=(cx,cy,cz)
        T[4*i+2,:3]=(zo,row*1.0,kk*1.0)
    tw=1024;th=max(1,(4*n+tw-1)//tw)
    TT=np.zeros((th,tw,4),np.float32);TT.reshape(-1,4)[:4*n]=T
    for look,rots in DYNV.items():                      # z 偏移是堆完才定下来的，这里才换成真表
        for r in list(rots):
            g,kk,zo=var[rots[r]];gx,gy,gz=g.shape
            rots[r]=(float(zo),float(ROWS[look]),float(kk),gx/kk,gy/kk,gz/kk)
    return IID,TT,MOD,PAL,DYNV

def load_appearance(path):
    """资源包：只管长相。{"looks": {"球": {"model":"models/ball.vox","k":16,
                                          "tint":[255,200,80],"palette":{"12":[90,140,70,255]},
                                          "rots":[0,90,180,270]}}}
    model 相对这个 json 自己所在的目录（包自带模型），写成 scene.json 里 models 的键也认。"""
    cfg=json.load(open(path,encoding='utf-8-sig'))
    looks=cfg.get('looks') or {}
    d0=os.path.dirname(os.path.abspath(path))
    out=[]
    for name,d in looks.items():
        if not isinstance(d,dict):raise ValueError('资源包 %s 里的 look %r 得是个对象'%(path,name))
        e=dict(d);e['look']=name
        e['model']=d.get('model') or name
        if not os.path.isabs(e['model']):e['model']=os.path.normpath(os.path.join(d0,e['model']))
        out.append(e)
    return out

def load_behavior(path,looks):
    """行为包：只管动作。{"entities": {"滚球": {"look":"球","spawn":[64,24,64],"facing":0,
            "motion":{"type":"orbit","center":[64,24,64],"radius":6,"speed":60},"spin":0}}}
    look 必须在资源包里存在，对不上就在加载时报错，不留到运行时。"""
    cfg=json.load(open(path,encoding='utf-8-sig'))
    ents=cfg.get('entities') or {}
    have={e['look'] for e in (looks or [])}
    out=[]
    for name,d in ents.items():
        if not isinstance(d,dict):raise ValueError('行为包 %s 里的实体 %r 得是个对象'%(path,name))
        look=d.get('look')
        if not look:raise ValueError('行为包里的实体 %r 没写 look'%name)
        if look not in have:raise ValueError('行为包里的实体 %r 引用了资源包里没有的 look %r'%(name,look))
        e=dict(d);e['name']=name
        out.append(e)
    return out

def _find_packs(base,pk):
    """两个包在哪：scene.json 的 packs 写了就用写的，没写就按约定路径找，找不到当没有。"""
    ap=pk.get('appearance');bp=pk.get('behavior')
    if ap is None:
        d=os.path.join(base,'resource_pack','appearance.json')
        ap=d if os.path.exists(d) else None
    else:
        ap=os.path.join(base,ap)
        if not os.path.exists(ap):raise FileNotFoundError('scene.json 指的 resource pack 不存在：%s'%ap)
    if bp is None:
        d=os.path.join(base,'behavior_pack','behavior.json')
        bp=d if os.path.exists(d) else None
    else:
        bp=os.path.join(base,bp)
        if not os.path.exists(bp):raise FileNotFoundError('scene.json 指的 behavior pack 不存在：%s'%bp)
    if bp and not ap:raise ValueError('有行为包却没有资源包：动作知道要动，但不知道长什么样')
    return ap,bp

def _relax(L,iters=24):
    """6 邻域光扩散：邻居减 1 传过来，直到不再变。光照最大 15，所以十几轮必收敛。"""
    L=np.asarray(L,np.int16)
    for _ in range(iters):
        ch=False
        for ax in (0,1,2):
            for d in (1,-1):
                a=[slice(None)]*3;b=[slice(None)]*3
                if d>0:a[ax]=slice(1,None);b[ax]=slice(None,-1)
                else:a[ax]=slice(None,-1);b[ax]=slice(1,None)
                v=np.clip(L[tuple(b)]-1,0,15);m=np.maximum(L[tuple(a)],v)
                if not np.array_equal(m,L[tuple(a)]):ch=True
                L[tuple(a)]=m
        if not ch:break
    return L.astype(np.uint8)

def build_light(W3D,emissive=None,extra=None):
    """天光 + 方块光（都是 0..15）。天光：头顶没挡就是 15，再横向衰减；方块光：从发光方块往外扩。
    extra 是额外的遮挡（模型实例）：模型也要挡天光，不然地下那块会比同一位置的方块亮一截。"""
    W3D=np.asarray(W3D);WX,WY,WZ=_check_ws(W3D.shape);ws=(WX,WY,WZ)
    solid=(W3D!=0) if extra is None else ((W3D!=0)|(np.asarray(extra)!=0))
    if solid.shape!=ws:raise ValueError(_ERR_SIZE%('extra',solid.shape,ws))
    cum=np.maximum.accumulate(solid[:,::-1,:],axis=1)[:,::-1,:]     # cum[y]：这一格头上（含自己）有没有实体
    L=np.where((~solid)&(~cum),15,0)
    B=np.zeros(W3D.shape,np.int16)
    for k,v in (emissive or {}).items():B[W3D==int(k)]=int(v)
    return _relax(L),_relax(B)

def _fill(H,body,surf,ws):        # 高度图 → 体素：每列填到 H[x,z]，最上面一格换成 surf；ws 是三轴格数
    WX,WY,WZ=_check_ws(ws)
    H=np.clip(np.round(H).astype(np.int32),0,WY-1)
    if not 0<=int(body)<=_BLOCK_ID_MAX:raise ValueError('solid 方块 id %r 超出范围 0..%d'%(body,_BLOCK_ID_MAX))
    if surf is not None and not 0<=int(surf)<=_BLOCK_ID_MAX:raise ValueError('surface 方块 id %r 超出范围 0..%d'%(surf,_BLOCK_ID_MAX))
    W3D=np.where(np.arange(WY)[None,:,None]<=H[:,None,:],int(body),0).astype(np.uint16)
    if surf is not None:
        W3D[np.arange(WX)[:,None],H,np.arange(WZ)[None,:]]=int(surf)
    return W3D

def _gen_world(spec,ws):
    WX,WY,WZ=_check_ws(ws)
    g=str(spec.get('gen','flat')).lower();seed=int(spec.get('seed',1))
    body=int(spec.get('solid',1));surf=spec.get('surface')
    x=np.arange(WX)[:,None];z=np.arange(WZ)[None,:]
    if g in ('hills','caves'):
        rng=np.random.default_rng(seed);base=float(spec.get('base',12));amp=float(spec.get('amp',6))
        f1,f2=rng.uniform(0.05,0.12,2);p1,p2,p3,p4=rng.uniform(0,6.283,4)
        H=base+amp*(0.6*np.sin(x*f1+p1)*np.cos(z*f1+p2)+0.4*np.sin(x*f2+p3)*np.cos(z*f2+p4))
    else:H=np.full((WX,WZ),float(spec.get('top',12)))
    W3D=_fill(H*np.ones((WX,WZ)),body,surf,(WX,WY,WZ))
    if g=='caves':
        rng=np.random.default_rng(seed+1);p=rng.uniform(0,6.283,3)
        th=float(spec.get('threshold',0.55))
        n=(np.sin(np.arange(WX)[:,None,None]*0.09+p[0])*np.sin(np.arange(WY)[None,:,None]*0.16+p[1])
          *np.sin(np.arange(WZ)[None,None,:]*0.09+p[2]))
        W3D[n>th]=0;W3D[:,0,:]=body                     # 挖洞，但保一层地基，别让世界漏底
    return W3D

def load_world(spec,base='.',size=None):
    """三种来源：world.npy 直接读 / PNG 高度图 / gen 生成器。返回 uint16 (WX,WY,WZ)，方块 id 0..2048。
    .npy 从数组形状取尺寸；生成器/高度图可在 world.size 写 [WX,WY,WZ]；旧场景缺省仍是 128×96×128。
    三轴 1..1024；size 参数给直连调用者兜底，优先级低于 spec['size']。"""
    if isinstance(spec,str):spec={'source':spec}
    src=spec.get('source');req=spec.get('size') if isinstance(spec,dict) else None
    if req is None:req=size
    if req is not None:req=_check_ws(req)
    if src and str(src).lower().endswith('.npy'):
        W3D=_w3_16(np.load(os.path.join(base,src)),'world.npy')   # 旧 uint8 文件自动升位成 uint16
        ws=_check_ws(W3D.shape)
        if req is not None and ws!=req:raise ValueError('world.npy 的形状 %r 跟 world.size %r 对不上'%(ws,req))
        return W3D
    if src and str(src).lower().endswith(('.png','.jpg','.bmp')):
        WX,WY,WZ=req if req is not None else _DEFAULT_WS
        a=_png(os.path.join(base,src),size=None)[:,:,:3].astype(np.float32)
        if a.shape[:2]!=(WZ,WX):raise ValueError(_ERR_SIZE%('高度图（宽,高）',a.shape[:2][::-1],(WX,WZ)))
        H=(a.mean(2)/255.0).T*float(spec.get('maxh',WY-1))      # 图片行是 z、列是 x，转成 [x,z]
        return _fill(H,int(spec.get('solid',1)),spec.get('surface'),(WX,WY,WZ))
    if src:raise ValueError('不认识的世界文件：%s（只支持 .npy / 图片高度图）'%src)
    WX,WY,WZ=req if req is not None else _DEFAULT_WS
    return _gen_world(spec,(WX,WY,WZ))

def _assemble(base,cfg,blocks=None,rw=None):
    TEXS,TEXA,S_FACE,emis,names=load_atlas(base,blocks if blocks is not None else cfg.get('blocks'))
    W3D=load_world(cfg.get('world') or {},base);ws=W3D.shape
    BID,BTAB=build_blocks(W3D,load_sizes(base,blocks if blocks is not None else cfg.get('blocks')))
    apack,bpack=_find_packs(base,cfg.get('packs') or {})
    looks=load_appearance(apack) if apack else []
    ents=load_behavior(bpack,looks) if bpack else []
    IID,MINS,MODELS,PAL,DYNV=build_instances(W3D,cfg.get('models'),cfg.get('instances'),base,looks)
    ins=(IID!=0)
    lt=cfg.get('light') or {}
    if lt.get('source'):
        a=np.load(os.path.join(base,lt['source']))
        if a.shape[:3]!=ws:raise ValueError('light.source 的形状 %r 跟世界尺寸 %r 对不上'%(a.shape[:3],ws))
        LIGHT=np.ascontiguousarray(a[...,0]).astype(np.uint8);BLIGHT=np.ascontiguousarray(a[...,1]).astype(np.uint8)
    else:
        for k,v in (lt.get('emissive') or {}).items():emis[int(k)]=int(v)
        LIGHT,BLIGHT=build_light(W3D,emis,ins if ins.any() else None)
    cam=cfg.get('camera') or {};r=dict(cfg.get('render') or {})
    for k,v in (('ao',True),('skip16',True),('sdf',True),('pyr',False),('mip',True),('fov',72.0),('view_dist',FARFOG)):r.setdefault(k,v)
    r['fl']=float(r.get('fl') or ((int(rw)/2 if rw else RW/2))/math.tan(math.radians(float(r['fov']))/2))   # 没给 fl 就按水平 fov 和实际渲染宽度推
    return {'W3D':W3D,'BID':BID,'BTAB':BTAB,'IID':IID,'MINS':MINS,'MODELS':MODELS,'PAL':PAL,'DYNV':DYNV,'ENT':ents,
            'LIGHT':LIGHT,'BLIGHT':BLIGHT,'MACRO':build_macro(W3D,ins if ins.any() else None),
            'TEXS':TEXS,'TEXA':TEXA,'S_FACE':S_FACE,'blocks':names,
            'camera':{'pos':tuple(cam.get('pos',(W3D.shape[0]/2.0,max(1.0,W3D.shape[1]-6.0),W3D.shape[2]/2.0))),'yaw':float(cam.get('yaw',0.0)),'pitch':float(cam.get('pitch',1.2))},
            'sun':tuple((cfg.get('sun') or {}).get('dir',(0.4,-0.8,0.3))),'render':r}

def load_scene(path,rw=None):
    """读一个场景目录（或直接给 scene.json）。返回的东西直接能喂 make_engine。rw 是渲染宽度，只影响没显式写 fl 时按 fov 推的焦距。"""
    p=os.path.abspath(path)
    if os.path.isdir(p):p=os.path.join(p,'scene.json')
    if not os.path.exists(p):raise FileNotFoundError('找不到场景文件：%s'%p)
    return _assemble(os.path.dirname(p),json.load(open(p,encoding='utf-8-sig')),rw=rw)

def make_engine(ctx,b,stat=False,rw=None,rh=None,wg=None,shader_dir=None,backend=None):
    """把手里的场景包变成渲染器。compute 后端 ctx 要 require=430；macOS fragment 后端要 require=410。
    backend=None 时按平台自动选（Windows/Linux=compute，macOS=fragment）。
    顺手把数组规整成 C 连续——npy 切片、转置出来的数组不是连续的，直接喂 texture3d 会报 ndarray is not C-contiguous。"""
    r=b['render']
    W3D=_w3_16(b['W3D'])
    LIGHT=np.ascontiguousarray(b['LIGHT'],dtype=np.uint8);BLIGHT=np.ascontiguousarray(b['BLIGHT'],dtype=np.uint8)
    MACRO=np.ascontiguousarray(b['MACRO'],dtype=np.int32)
    return BoundLopeGL(ctx,W3D,LIGHT,BLIGHT,MACRO,b['TEXS'],b['TEXA'],b['S_FACE'],
        sdf=bool(r.get('sdf',True)),pyr=bool(r.get('pyr',False)),skip16=bool(r.get('skip16',True)),stat=stat,
        BID=b.get('BID'),BTAB=b.get('BTAB'),IID=b.get('IID'),MINS=b.get('MINS'),MODELS=b.get('MODELS'),PAL=b.get('PAL'),
        DYNV=b.get('DYNV'),ENT=b.get('ENT'),rw=rw,rh=rh,wg=wg,mip=bool(r.get('mip',True)),view_dist=float(r.get('view_dist',FARFOG)),
        shader_dir=shader_dir,backend=backend)

def demo_scene():
    """一份不用任何素材的内置场景：起伏地形 + 草皮 + 一个发光方块。拿来验管路用。"""
    blocks={'blocks':[{'id':1,'name':'stone','color':[127,127,127]},
                      {'id':2,'name':'dirt','color':[140,116,92]},
                      {'id':3,'name':'grass','color':[96,160,64]},
                      {'id':4,'name':'torch','color':[255,214,120],'light':14}]}
    cfg={'world':{'gen':'hills','base':10,'amp':5,'solid':1,'surface':3,'seed':7},
         'camera':{'pos':[64,24,20],'yaw':0.0,'pitch':0.35},
         'sun':{'dir':[0.4,-0.8,0.3]},'render':{'fov':72,'ao':True,'skip16':True}}
    b=_assemble('',cfg,blocks)
    col=b['W3D'][64,:,64];h=int(np.nonzero(col)[0].max())     # 火把插到这一列地形顶上，好看见方块光
    b['W3D'][64,h+1,64]=4
    b['LIGHT'],b['BLIGHT']=build_light(b['W3D'],{4:14})
    return b


# ================= 本地运行入口：这是给人跑的程序，不是拿去 import 的模块 =================
class _Blit:
    """把引擎的 RW×RH 纹理贴到窗口：外部 present shader，可热重载，失败保留旧 program。"""
    def __init__(s,ctx,shader_dir=None,backend=None):
        s.ctx=ctx;s.shader_dir=_resolve_shader_dir(shader_dir)
        s.kind='fragment' if (backend or _default_backend())=='fragment' else 'compute'
        s.prog=None;s.vao=None;s.reload()

    def reload(s):
        vs=_read_shader(s.kind,'present_vs',s.shader_dir)
        fs=_read_shader(s.kind,'present_fs',s.shader_dir)
        prog=s.ctx.program(vertex_shader=vs,fragment_shader=fs)
        _uni(prog,'src',0)
        vao=s.ctx.vertex_array(prog,[])
        oldp,oldv=s.prog,s.vao
        s.prog=prog;s.vao=vao
        if oldv is not None:
            try:oldv.release()
            except Exception:pass
        if oldp is not None:
            try:oldp.release()
            except Exception:pass
        return True

    def draw(s,tex):
        tex.use(0);s.vao.render(moderngl.TRIANGLES,vertices=3)

    def release(s):
        for o in (s.vao,s.prog):
            if o is not None:
                try:o.release()
                except Exception:pass
        s.vao=s.prog=None


def _gl_blit(ctx,shader_dir=None,backend=None):
    """兼容旧调用：返回对象带 .prog/.vao/.reload()/.draw()/.release()。"""
    return _Blit(ctx,shader_dir,backend)


def _ext_call(fn,args):
    """按函数实际能接的位置参数个数裁剪调用，兼容 0~3 个参数的扩展回调。"""
    try:
        sig=inspect.signature(fn)
        if any(p.kind==inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values()):return fn(*args)
        ps=[p for p in sig.parameters.values() if p.kind in (inspect.Parameter.POSITIONAL_ONLY,inspect.Parameter.POSITIONAL_OR_KEYWORD)]
        return fn(*args[:len(ps)])
    except (ValueError,TypeError):
        return fn(*args)


class ExtensionAPI:
    """扩展拿到的最小稳定接口。state 按扩展文件路径持久化，热重载后仍在。"""
    def __init__(s,manager,key,name,engine,state):
        s.manager=manager;s.key=key;s.name=name;s.engine=engine;s.state=state
        s.backend=engine.backend
        s.capabilities=dict(manager.capabilities)
        s._frame=[];s._keys=[];s._unloads=[];s._commands={}

    def on_frame(s,fn=None):
        if fn is None:return lambda f:(s._frame.append(f),f)[1]
        s._frame.append(fn);return fn

    def on_key(s,fn=None):
        if fn is None:return lambda f:(s._keys.append(f),f)[1]
        s._keys.append(fn);return fn

    def on_unload(s,fn=None):
        if fn is None:return lambda f:(s._unloads.append(f),f)[1]
        s._unloads.append(fn);return fn

    def command(s,name,fn=None):
        if fn is not None:
            s._commands[str(name)]=fn;return fn
        def deco(f):
            s._commands[str(name)]=f;return f
        return deco

    def log(s,*a):
        print('[ext:%s]'%s.name,*a,flush=True)

    def require(s,*caps):
        bad=[]
        for c in caps:
            if c not in s.capabilities or not s.capabilities[c]:bad.append(c)
        if bad:
            raise RuntimeError('扩展 %s 需要当前后端不支持的能力：%s（当前后端 %s）'%(s.name,'、'.join(bad),s.backend))


class ExtensionManager:
    """自动发现 + 一键加载 + 热重载。目录里每个 .py 写 def register(api): ... 即可；
    显式 --extension FILE 也可单独加载。轮询文件内容签名（mtime+size+sha1），帧边界原子替换；
    加载/重载失败时旧模块和旧状态保持不动。"""
    def __init__(s,engine,dirs=None,files=None,watch=False):
        s.engine=engine;s.watch=bool(watch)
        s.dirs=[os.path.abspath(d) for d in (dirs or [])]
        s.files=[os.path.abspath(f) for f in (files or [])]
        s.mods={};s.states={};s._counter=0;s._last_poll=0.0
        s.capabilities={
            'backend':engine.backend,
            'compute_shader':engine.backend=='compute',
            'static_instances':engine.backend=='compute',
            'dynamic_instances':engine.backend=='compute',
            'shader_reload':True,
            'extension_reload':True,
            'gl_major':4,
        }

    def _discover(s):
        out={}
        for f in s.files:
            if os.path.isfile(f):out[os.path.realpath(f)]=f
            else:print('[ext] 找不到扩展文件：%s'%f,flush=True)
        for d in s.dirs:
            if not os.path.isdir(d):
                print('[ext] 找不到扩展目录：%s'%d,flush=True);continue
            for name in sorted(os.listdir(d)):
                if name.startswith('_') or not name.endswith('.py'):continue
                p=os.path.join(d,name)
                if os.path.isfile(p):out[os.path.realpath(p)]=os.path.abspath(p)
        return out

    @staticmethod
    def _sig(path):
        try:
            b=open(path,'rb').read();st=os.stat(path)
            return (st.st_mtime_ns,st.st_size,hashlib.sha1(b).hexdigest())
        except OSError:return None

    def _teardown(s,rec):
        if not rec:return
        api=rec.get('api')
        for fn in list(rec.get('unload',[])):
            try:_ext_call(fn,(s.engine,api))
            except Exception:
                print('[ext] 卸载回调出错（%s）：'%rec.get('name','?'),flush=True);traceback.print_exc()
        mod=rec.get('module')
        if mod is not None:
            u=getattr(mod,'unload',None)
            if callable(u):
                try:_ext_call(u,(api,))
                except Exception:
                    print('[ext] 模块 unload 出错（%s）：'%rec.get('name','?'),flush=True);traceback.print_exc()
            sys.modules.pop(rec.get('modname',''),None)

    def _load_one(s,key,path,is_reload=False,quiet=False):
        sig=s._sig(path)
        old=s.mods.get(key)
        state=s.states.setdefault(key,{})
        backup=dict(state)
        name=os.path.splitext(os.path.basename(path))[0]
        s._counter+=1;modname='boundlope_ext_%d'%s._counter
        api=ExtensionAPI(s,key,name,s.engine,state)
        mod=types.ModuleType(modname);mod.__file__=path;mod.__package__=''
        d=os.path.dirname(path);added=False
        if d and d not in sys.path:
            sys.path.insert(0,d);added=True
        try:
            src=open(path,'rb').read()
            code=compile(src,path,'exec')
            sys.modules[modname]=mod
            exec(code,mod.__dict__)
            reg=getattr(mod,'register',None)
            if not callable(reg):raise RuntimeError('缺少 register(api) 函数')
            _ext_call(reg,(api,))
        except Exception as e:
            sys.modules.pop(modname,None)
            state.clear();state.update(backup)
            if added:
                try:sys.path.remove(d)
                except ValueError:pass
            print('[ext] %s失败：%s（%s）'%('重载' if is_reload else '加载',name,e),flush=True)
            traceback.print_exc()
            return False
        if added:
            pass          # 保留扩展目录在 sys.path 里，允许扩展 import 同目录的辅助模块
        rec={'path':path,'sig':sig,'module':mod,'modname':modname,'name':name,'api':api,
             'frame':list(api._frame),'keys':list(api._keys),'unload':list(api._unloads),
             'commands':dict(api._commands)}
        if old is not None:s._teardown(old)
        s.mods[key]=rec
        if not quiet:
            print('[ext] %s %s（%s）'%('已重载' if is_reload else '已加载',name,'、'.join(rec['commands'].keys()) or '无命令'),flush=True)
        return True

    def scan(s,force=False,quiet=False):
        if not force and not s.watch:return
        new=s._discover()
        changed=False
        for key in list(s.mods.keys()):
            if key not in new:
                s._teardown(s.mods.pop(key));changed=True
                if not quiet:print('[ext] 已卸载消失的扩展：%s'%key,flush=True)
        for key,path in sorted(new.items()):
            rec=s.mods.get(key);sig=s._sig(path)
            if rec is None or sig!=rec['sig']:
                if s._load_one(key,path,is_reload=rec is not None,quiet=quiet):changed=True
        s._last_poll=time.monotonic()
        return changed

    def reload_all(s):
        """F7 / 一键：重载所有已发现扩展（保留 state），同时发现新文件、卸载已删除文件。"""
        new=s._discover()
        for key in list(s.mods.keys()):
            if key not in new:s._teardown(s.mods.pop(key))
        ok=True
        for key,path in sorted(new.items()):
            if not s._load_one(key,path,is_reload=key in s.mods):ok=False
        s._last_poll=time.monotonic()
        return ok

    def unload_all(s):
        for key in list(s.mods.keys()):s._teardown(s.mods.pop(key))

    def frame(s,dt):
        for rec in list(s.mods.values()):
            for fn in list(rec.get('frame',[])):
                try:_ext_call(fn,(dt,s.engine,rec['api']))
                except Exception:
                    print('[ext] on_frame 出错（%s），移除该回调：'%rec.get('name','?'),flush=True)
                    traceback.print_exc()
                    try:rec['frame'].remove(fn)
                    except ValueError:pass

    def key_down(s,key):
        for rec in list(s.mods.values()):
            for fn in list(rec.get('keys',[])):
                try:_ext_call(fn,(key,s.engine,rec['api']))
                except Exception:
                    print('[ext] on_key 出错（%s）：'%rec.get('name','?'),flush=True);traceback.print_exc()

    def run_command(s,name,*args):
        if '.' in name:
            ext,cmd=name.split('.',1);rec=None
            for r in s.mods.values():
                if r.get('name')==ext:rec=r;break
            if rec is None or cmd not in rec.get('commands',{}):raise KeyError('没有命令 %s'%name)
            return rec['commands'][cmd](*args)
        hits=[]
        for rec in s.mods.values():
            if name in rec.get('commands',{}):hits.append(rec['commands'][name])
        if not hits:raise KeyError('没有命令 %s（可用扩展.命令 指定）'%name)
        if len(hits)>1:raise KeyError('多个扩展都有命令 %s，请用 扩展名.命令 指定'%name)
        return hits[0](*args)

    def status(s):
        return [{'name':r['name'],'path':r['path'],'commands':sorted(r.get('commands',{}).keys())} for r in s.mods.values()]


def _default_ext_dirs():
    dirs=[]
    if '__file__' in globals():
        d=os.path.join(os.path.dirname(os.path.abspath(__file__)),'extensions')
        if os.path.isdir(d):dirs.append(d)
    if not dirs:
        d=os.path.join(os.getcwd(),'extensions')
        if os.path.isdir(d):dirs.append(d)
    return dirs


def _shader_signature(shader_dir,backend):
    kind='fragment' if backend=='fragment' else 'compute'
    out={}
    for role,p in _shader_paths(kind,shader_dir).items():
        try:
            st=os.stat(p);data=open(p,'rb').read()
            out[role]=(st.st_mtime_ns,st.st_size,hashlib.sha1(data).hexdigest())
        except OSError:out[role]=None
    return out


def main(argv=None):
    """python 平台发布文件名.py [场景目录] [宽 高] [--res RW RH] [--view-dist N] [--frames N]
        [--shader-dir DIR] [--backend auto|compute|fragment]
        [--extensions DIR]... [--extension FILE]... [--no-extensions] [--watch]

    WASD 平移、空格/Shift 升降、移动鼠标转头、Esc/Q 退出，标题栏实时显示帧率。
    F5 重载全部（shader + 扩展），F6 只重载 shader，F7 只重载扩展；--watch 每 0.5s 自动检查变更。
    不给场景就是 scenes/demo；不给宽高就是 960x600（窗口只做放大，画面从显卡直接贴屏）。
    --res RW RH 直接改渲染分辨率（compute 后端宽整除 8、高整除 4；fragment 后端任意正整数），
    --view-dist N 覆盖 scene.json 的视距（1..1024，默认 80）；
    扩展放 extensions/*.py，写 def register(api): ... 即自动发现；--extension 可单独加文件。
    """
    a=list(sys.argv[1:] if argv is None else argv)
    b=[]
    for tok in a:
        if tok.startswith(('--backend=','--shader-dir=','--extensions=','--extension=')):
            k,v=tok.split('=',1);b.extend([k,v])
        else:b.append(tok)
    a=b
    frames=None;res=None;view=None;shader_dir=None;backend_req=None;watch=False;no_ext=False
    ext_dirs=[];ext_files=[];rest=[];i=0
    while i<len(a):
        t=a[i]
        if t=='--frames':
            try:frames=int(a[i+1])
            except (IndexError,ValueError):raise SystemExit('--frames 后面要跟一个整数')
            i+=2
        elif t=='--res':
            try:res=(int(a[i+1]),int(a[i+2]))
            except (IndexError,ValueError):raise SystemExit('--res 后面要跟两个整数：--res 宽 高，例如 --res 640 400')
            i+=3
        elif t=='--view-dist':
            try:view=float(a[i+1])
            except (IndexError,ValueError):raise SystemExit('--view-dist 后面要跟一个 1..1024 的数')
            i+=2
        elif t=='--shader-dir':
            if i+1>=len(a):raise SystemExit('--shader-dir 后面要跟目录')
            shader_dir=a[i+1];i+=2
        elif t=='--backend':
            if i+1>=len(a):raise SystemExit('--backend 后面要跟 auto / compute / fragment')
            backend_req=a[i+1].lower();i+=2
        elif t=='--extensions':
            if i+1>=len(a):raise SystemExit('--extensions 后面要跟目录')
            ext_dirs.append(a[i+1]);i+=2
        elif t=='--extension':
            if i+1>=len(a):raise SystemExit('--extension 后面要跟 .py 文件')
            ext_files.append(a[i+1]);i+=2
        elif t=='--no-extensions':no_ext=True;i+=1
        elif t=='--watch':watch=True;i+=1
        elif t.startswith('--'):raise SystemExit('不认识的选项：%s'%t)
        else:rest.append(t);i+=1
    if backend_req not in (None,'auto','compute','fragment'):
        raise SystemExit('--backend 只能是 auto / compute / fragment')
    backend=None if backend_req in (None,'auto') else backend_req
    backend_eff=backend or _default_backend()
    if view is not None and not (1.0<=view<=_WORLD_MAX):raise SystemExit('视距 %r 不合法：要在 1..%d 之间'%(view,_WORLD_MAX))
    path=rest[0] if rest else os.path.join('scenes','demo')
    W=int(rest[1]) if len(rest)>1 else 960
    H=int(rest[2]) if len(rest)>2 else 600
    rw,rh=res if res else (RW,RH)
    if rw<1 or rh<1:raise SystemExit('渲染分辨率 %dx%d 不合法'%(rw,rh))
    if backend_eff=='compute' and (rw<8 or rh<4 or rw%8 or rh%4):
        raise SystemExit('compute 后端的渲染分辨率 %dx%d 不合法：宽要能被 8 整除、高要能被 4 整除（工作组 8x4）'%(rw,rh))
    try:import pygame
    except Exception:raise SystemExit('开窗口要 pygame-ce：pip install pygame-ce')
    if moderngl is None:raise SystemExit('要 moderngl 5.x：pip install moderngl')
    pygame.init()
    ctx=None;blit=None;vao=None;eng=None
    gl_major,gl_minor=(4,1) if backend_eff=='fragment' else (4,3)
    def _make_scene(ctx):
        bb=load_scene(path,rw)
        if view is not None:bb['render']['view_dist']=view
        ee=make_engine(ctx,bb,rw=rw,rh=rh,shader_dir=shader_dir,backend=backend_eff)
        return bb,ee
    try:                                   # 首选：GL 窗口。渲染上下文直接长在窗口上，画面从显卡到屏幕，CPU 一个像素都不碰
        pygame.display.gl_set_attribute(pygame.GL_CONTEXT_MAJOR_VERSION,gl_major)
        pygame.display.gl_set_attribute(pygame.GL_CONTEXT_MINOR_VERSION,gl_minor)
        pygame.display.gl_set_attribute(pygame.GL_CONTEXT_PROFILE_MASK,pygame.GL_CONTEXT_PROFILE_CORE)
        try:pygame.display.gl_set_attribute(pygame.GL_CONTEXT_FORWARD_COMPATIBLE_FLAG,1)
        except Exception:pass
        sur=pygame.display.set_mode((W,H),pygame.OPENGL|pygame.DOUBLEBUF)
        ctx=moderngl.create_context()
        b,eng=_make_scene(ctx)
        blit=_Blit(ctx,shader_dir,backend_eff)
    except Exception as e:                 # 没有所需 core 上下文就退回软件显示：回读 + pygame 放大
        print('GL 窗口开不了（%s），退回软件显示：帧率会低不少'%e)
        if ctx is not None:
            try:ctx.release()
            except Exception:pass
            ctx=None
        blit=None
        try:pygame.display.quit();pygame.display.init()
        except Exception:pass
        sur=pygame.display.set_mode((W,H))
        ctx=moderngl.create_standalone_context(require=(410 if backend_eff=='fragment' else 430))
        b,eng=_make_scene(ctx)
    for e in (b.get('ENT') or ()):eng.spawn(e['name'])    # 行为包里定义的活体，进场景就先造出来
    extmgr=None
    if (not no_ext) or ext_files:
        dirs=[] if no_ext else (list(ext_dirs) if ext_dirs else _default_ext_dirs())
        extmgr=ExtensionManager(eng,dirs=dirs,files=ext_files,watch=watch)
        extmgr.scan(force=True)
    shader_sig=_shader_signature(eng.shader_dir,backend_eff)
    last_poll=time.monotonic()
    c,r=b['camera'],b['render']
    cam=[float(v) for v in c['pos']];yaw=float(c['yaw']);pitch=float(c['pitch'])
    pygame.display.set_caption('BoundLopeGL [%s]'%backend_eff)
    pygame.event.set_grab(True);pygame.mouse.set_visible(False)    # 鼠标锁在窗口里、光标藏起来，转头全靠它
    clk=pygame.time.Clock();fps=0.0;n=0
    pygame.mouse.get_rel()                                         # 丢掉开窗前攒下的位移，否则一进场就猛转一下
    sens=0.0022                                                    # 每像素多少弧度：大约 450 像素转 60 度

    def _reload_shaders():
        nonlocal shader_sig
        try:
            eng.reload_shaders()
            if blit is not None:blit.reload()
            shader_sig=_shader_signature(eng.shader_dir,backend_eff)
            print('[热重载] shader 已重载',flush=True)
        except Exception as ex:
            shader_sig=_shader_signature(eng.shader_dir,backend_eff)
            print('[热重载] shader 重载失败，继续用旧版本：%s'%ex,flush=True)
            traceback.print_exc()

    def _reload_extensions():
        if extmgr is None:return
        try:extmgr.reload_all();print('[热重载] 扩展已重载',flush=True)
        except Exception as ex:
            print('[热重载] 扩展重载失败，继续用旧模块：%s'%ex,flush=True);traceback.print_exc()

    while True:
        dt=max(clk.tick(0)/1000.0,1e-4)
        for e in pygame.event.get():
            if e.type==pygame.QUIT:
                if extmgr is not None:extmgr.unload_all()
                return
            if e.type==pygame.KEYDOWN:
                if e.key in (pygame.K_ESCAPE,pygame.K_q):
                    if extmgr is not None:extmgr.unload_all()
                    return
                if e.key==pygame.K_F5:
                    _reload_shaders();_reload_extensions();continue
                if e.key==pygame.K_F6:
                    _reload_shaders();continue
                if e.key==pygame.K_F7:
                    _reload_extensions();continue
                if extmgr is not None:extmgr.key_down(e.key)
        if watch:
            now=time.monotonic()
            if now-last_poll>=0.5:
                last_poll=now
                sig=_shader_signature(eng.shader_dir,backend_eff)
                if sig!=shader_sig:_reload_shaders()
                if extmgr is not None:extmgr.scan()
        k=pygame.key.get_pressed()
        sp=14.0*dt
        fx,fz=math.sin(yaw),math.cos(yaw)          # 水平前进方向；右方向是 (fz,-fx)
        if k[pygame.K_w]:cam[0]+=fx*sp;cam[2]+=fz*sp
        if k[pygame.K_s]:cam[0]-=fx*sp;cam[2]-=fz*sp
        if k[pygame.K_d]:cam[0]+=fz*sp;cam[2]-=fx*sp
        if k[pygame.K_a]:cam[0]-=fz*sp;cam[2]+=fx*sp
        if k[pygame.K_SPACE]:cam[1]+=sp
        if k[pygame.K_LSHIFT] or k[pygame.K_RSHIFT]:cam[1]-=sp
        if cam[1]<1.0:cam[1]=1.0
        elif cam[1]>b['W3D'].shape[1]-1.0:cam[1]=b['W3D'].shape[1]-1.0
        mx,my=pygame.mouse.get_rel()               # 鼠标位移就是转头量，跟帧率无关，不会快慢不一
        if mx or my:
            yaw+=mx*sens
            pitch+=my*sens                         # pitch 正方向是往下：鼠标往下推就是低头
            if pitch<-1.55:pitch=-1.55             # 别让视线翻过头顶
            elif pitch>1.55:pitch=1.55
        eng.dyn_tick(dt)                           # 行为包驱动的那批先走一步，再交给 GPU
        if extmgr is not None:extmgr.frame(dt)
        eng.render(cam,yaw,pitch,0,0,b['sun'],[],r['ao'],r['skip16'],r['fl'])
        if blit is not None:                       # GL 路：纹理直接贴屏，不回读、不建 Surface、不放大
            ctx.screen.use();ctx.viewport=(0,0,W,H)
            blit.draw(eng.img)
        else:                                      # 软件路：读回像素交给 pygame 放大
            s=pygame.surfarray.make_surface(np.ascontiguousarray(eng.read()[:,::-1,:]))   # GL 行 0 在底部，翻一下
            if s.get_size()!=(W,H):s=pygame.transform.scale(s,(W,H))
            sur.blit(s,(0,0))
        pygame.display.flip()
        fps=fps*0.9+0.1/dt;n+=1
        pygame.display.set_caption('BoundLopeGL  %.0f fps  %s  [%s]'%(fps,path,backend_eff))
        if frames is not None and n>=frames:
            if extmgr is not None:extmgr.unload_all()
            return


if __name__=='__main__':
    main()
