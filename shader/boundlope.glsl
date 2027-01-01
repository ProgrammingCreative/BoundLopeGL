#version 430 core
// BoundLopeGL -- compute-shader voxel ray tracer
// Copyright (C) 2026 <ProgrammingCreative>
//
// This program is free software: you can redistribute it and/or modify
// it under the terms of the GNU General Public License as published by
// the Free Software Foundation, either version 3 of the License, or
// (at your option) any later version.
//
// This program is distributed in the hope that it will be useful,
// but WITHOUT ANY WARRANTY; without even the implied warranty of
// MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
// GNU General Public License for more details.
//
// You should have received a copy of the GNU General Public License
// along with this program.  If not, see <https://www.gnu.org/licenses/>.

// ===== BoundLopeGL ===== 一个像素一条射线，三级跳：16³ 粗盒 → 4³ 块掩码 → 1³ 逐格精算
layout(local_size_x=8,local_size_y=4) in;      // 8x4=32 像素一个 tile；480/8=60、300/4=75，正好整除
layout(rgba8,binding=0) uniform image2D img_out;

uniform usampler3D u_w3d;        // 方块 id：每格 uint16（R16UI，0=空气，最大 2048）
uniform usampler3D u_light;
uniform usampler3D u_blight;
uniform usampler3D u_sdf;
uniform usampler3D u_pyr4,u_pyr16;
uniform int   u_pyron;
uniform isampler3D u_macro;
layout(std430,binding=1) buffer Mac4Buf{uvec2 m4[];};
layout(std430,binding=2) buffer StatBuf{uint stat[];};
layout(std430,binding=3) buffer WorkBuf{uint work[];};     // v1.3 持久工作组队列：work[0]=下一个要发的 tile 号，work[1]=收工计数（最后一个退出的清零）
uniform int u_stat;
uniform usampler2D u_tex;              // 方块贴图 2D 图集：图块 = 基础层号 + lod*u_txn，再换算成图集行列
uniform int u_txn,u_mip;         // 贴图 mip 金字塔：u_txn=基础层数（低层偏移 lod*u_txn），u_mip=0 关/1 开
uniform usampler2D u_sface;
uniform usampler3D u_bid;        // 每格一个 uint16：这一格属于几号自定义方块，0=普通格
uniform sampler2D u_btab;        // 方块表，每块两个纹素：(原点xyz)，(三轴边长xyz)
//@INS_BEGIN@
uniform usampler3D u_iid;        // 每格：这一格属于第几个模型实例，0=没有
uniform sampler2D  u_mins;       // 实例表，每实例 4 个纹素：(包围盒原点)(占几格)(zoff,palRow,每格体素数,0)
uniform int u_insn;              // 实例个数，0 就直接绕开整条实例分支
//@INS_END@
//@DYN_BEGIN@
uniform sampler2D u_dins;        // 动态实例表，每实例 6 个纹素：(AABB最小角xyz,k) (AABB边长xyz,z偏移) (调色板行,模型原边长xyz)
                                 // 后三个 = 世界→模型旋转矩阵 R（行主序 9 个数）+ 自由旋转标志（F.y）
uniform int u_dn;                // 动态实例个数，0 就整段不编
//@DYN_END@
//@MOD_BEGIN@
uniform usampler3D u_models;     // 所有模型沿 z 堆起来，每体素一个调色板索引，0=空（静态实例和动态实例共用）
uniform usampler2D u_pal;        // 调色板：一行 256 个 RGBA，一个 look 一行
//@MOD_END@

uniform vec3  u_cam;
uniform float u_yaw,u_pitch,u_fl;
uniform ivec2 u_off;
uniform vec3  u_ld;
uniform int   u_ao,u_skip,u_nsh,u_sdfon;
uniform vec4  u_sh[32];
uniform uint  u_ntiles,u_ntx,u_batch,u_wg;   // v1.3 持久线程：总 tile 数、每行 tile 数、每次抢多少 tile、发射的工作组数

const int RW=480,RH=300,WX=128,WY=96,WZ=128;
const int GX=8,GY=6,GZ=8;
const int MX=32,MY=24,MZ=32;
const float FARFOG=80.0;
const float FOG0=52.0,FOGK=0.083;
const int MAXIT=128;
const int TEXCOLS=16,TEXSHIFT=4;   // 2D 图集每行图块数（2 的幂）与位移；引擎按实际贴图数量注入

shared uvec2 sh_m4[64];        // 相机所在块 ±2 的 4x4x4 块掩码，一个 tile 的 32 个像素共用同一份
shared int sh_bx,sh_by,sh_bz;   // 窗口原点块坐标，拆三个 int：shared 里的 ivec3 是 16 字节对齐，Intel 驱动上容易错位
shared uint sh_batch;           // 本工作组这一轮抢到的起始 tile 号

uvec2 block_mask(int qx,int qy,int qz){          // 块坐标查掩码：窗口内走 LDS，出窗口才回 SSBO
    if(qx<0||qx>=MX||qy<0||qy>=MY||qz<0||qz>=MZ)return uvec2(0u,0u);
    int lx=qx-sh_bx,ly=qy-sh_by,lz=qz-sh_bz;
    if(lx>=0&&lx<4&&ly>=0&&ly<4&&lz>=0&&lz<4)return sh_m4[lx+4*ly+16*lz];   // 必须跟上面载入时的 k 拆分同序
    return m4[(qx*MY+qy)*MZ+qz];
}

bool solid_cell(int x,int y,int z){
    int qx=x-u_off.x,qy=y,qz=z-u_off.y;
    if(qy<0||qy>=WY||qx<0||qx>=WX||qz<0||qz>=WZ)return false;
    if(texelFetch(u_w3d,ivec3(qz,qy,qx),0).r!=0u)return true;
    //@INS_BEGIN@
    if(u_insn!=0&&texelFetch(u_iid,ivec3(qz,qy,qx),0).r!=0u)return true;
//@INS_END@
    return false;
}

int ao_corner(bool q1,bool q2,bool qc){
    if(q1&&q2)return 0;
    return 3-((q1?1:0)+(q2?1:0)+(qc?1:0));
}

float ao_face(vec3 bx,vec3 b,vec3 t1,vec3 t2,float f1,float f2){
    // 四个角共用邻居格：±t1、±t2 四个轴向邻格只查一次，共 8 次 solid_cell（原来 4 角 × 3 = 12 次）
    vec3 sm1=b-t1,sp1=b+t1,sm2=b-t2,sp2=b+t2;
    bool m1=solid_cell(int(floor(sm1.x)),int(floor(sm1.y)),int(floor(sm1.z)));
    bool p1=solid_cell(int(floor(sp1.x)),int(floor(sp1.y)),int(floor(sp1.z)));
    bool m2=solid_cell(int(floor(sm2.x)),int(floor(sm2.y)),int(floor(sm2.z)));
    bool p2=solid_cell(int(floor(sp2.x)),int(floor(sp2.y)),int(floor(sp2.z)));
    vec3 c00=sm1-t2,c10=sp1-t2,c01=sm1+t2,c11=sp1+t2;
    float a00=float(ao_corner(m1,m2,solid_cell(int(floor(c00.x)),int(floor(c00.y)),int(floor(c00.z)))));
    float a10=float(ao_corner(p1,m2,solid_cell(int(floor(c10.x)),int(floor(c10.y)),int(floor(c10.z)))));
    float a01=float(ao_corner(m1,p2,solid_cell(int(floor(c01.x)),int(floor(c01.y)),int(floor(c01.z)))));
    float a11=float(ao_corner(p1,p2,solid_cell(int(floor(c11.x)),int(floor(c11.y)),int(floor(c11.z)))));
    return (a00*(1.0-f1)+a10*f1)*(1.0-f2)+(a01*(1.0-f1)+a11*f1)*f2;
}

bool ray_box(int ix,int iy,int iz){
    int gx=(ix-u_off.x)>>4;
    int gy=iy>>4;
    int gz=(iz-u_off.y)>>4;
    if(gx<0||gx>=GX||gy<0||gy>=GY||gz<0||gz>=GZ)return true;
    return texelFetch(u_macro,ivec3(gz,gy,gx),0).r==0;
}

void main(){
    int tid=int(gl_LocalInvocationIndex);       // 0..31，先把 64 个块掩码搬进 LDS，每线程两个
    ivec3 cbl=ivec3((int(floor(u_cam.x))-u_off.x)>>2,int(floor(u_cam.y))>>2,(int(floor(u_cam.z))-u_off.y)>>2);
    if(tid==0){sh_bx=cbl.x-2;sh_by=cbl.y-2;sh_bz=cbl.z-2;}    // 只让 0 号线程写，32 个线程抢着写共享变量是未定义行为
    barrier();
    for(int k=tid;k<64;k+=32){
        int lx=k&3,ly=(k>>2)&3,lz=k>>4;   // k=lx+4*ly+16*lz，每层 16 个槽，别写成 k>>3
        int qx=sh_bx+lx,qy=sh_by+ly,qz=sh_bz+lz;
        sh_m4[k]=(qx>=0&&qx<MX&&qy>=0&&qy<MY&&qz>=0&&qz<MZ)?m4[(qx*MY+qy)*MZ+qz]:uvec2(0u,0u);
    }
    barrier();                                   // 必须整组都到齐；掩码一个工作组只搬一次，整帧复用

    for(;;){                                     // 持久循环：抢一批 8x4 tile 干完再抢下一批，不再每个 tile 起一个工作组
        if(tid==0)sh_batch=atomicAdd(work[0],u_batch);
        barrier();
        uint b0=sh_batch;
        if(b0>=u_ntiles)break;
        uint b1=b0+u_batch;if(b1>u_ntiles)b1=u_ntiles;
        for(uint ti=b0;ti<b1;ti++){
            int px=int(ti%u_ntx)*8+(tid&7);
            int py=int(ti/u_ntx)*4+(tid>>3);

    float scx=(float(px)-float(RW)*0.5+0.5)/u_fl;
    float scy=-(float(py)-float(RH)*0.5+0.5)/u_fl;

    float cy=cos(u_yaw),sy=sin(u_yaw);
    float cp=cos(u_pitch),sp=sin(u_pitch);
    vec3 rg=vec3(cy,0.0,-sy);
    vec3 up=vec3(-sy*sp,-cp,-cy*sp);
    vec3 fw=vec3(sy*cp,-sp,cy*cp);
    vec3 d=fw+rg*scx+up*scy;
    d=normalize(d);

    float x0=u_cam.x,y0=u_cam.y,z0=u_cam.z;
    float ex=x0,ey=y0,ez=z0;

    int stx=(d.x>0.0)?1:-1;
    int sty=(d.y>0.0)?1:-1;
    int stz=(d.z>0.0)?1:-1;
    float tdx=(d.x!=0.0)?abs(1.0/d.x):1e30;
    float tdy=(d.y!=0.0)?abs(1.0/d.y):1e30;
    float tdz=(d.z!=0.0)?abs(1.0/d.z):1e30;
    float tdx16=tdx*16.0,tdy16=tdy*16.0,tdz16=tdz*16.0;
    int bx1=(d.x>0.0)?1:0,by1=(d.y>0.0)?1:0,bz1=(d.z>0.0)?1:0;   // 预存正方向偏移，省掉每步重算三元表达式

    float tsh=1e30;
    vec3 shc=vec3(0.0);
    for(int i=0;i<u_nsh;i++){
        vec3 shpos=u_sh[i].xyz;
        float cs=cos(u_sh[i].w),ss=sin(u_sh[i].w);
        vec3 rel=vec3(x0,y0,z0)-shpos;
        float lx=rel.x*cs-rel.z*ss;
        float lz=rel.x*ss+rel.z*cs;
        float py_=rel.y;
        float dxr=d.x*cs-d.z*ss;
        float dzr=d.x*ss+d.z*cs;
        float tin=-1e30,tout=1e30;
        if(abs(dxr)<1e-8){
            if(lx<-0.3||lx>0.3){tin=1e30;tout=-1e30;}
        }else{
            float a=(-0.3-lx)/dxr,b=(0.3-lx)/dxr;
            if(a>b){float tmp=a;a=b;b=tmp;}
            tin=a;tout=b;
        }
        if(abs(d.y)<1e-8){
            if(py_<-0.8||py_>0.0){tin=1e30;tout=-1e30;}
        }else{
            float a=(-0.8-py_)/d.y,b=(0.0-py_)/d.y;
            if(a>b){float tmp=a;a=b;b=tmp;}
            tin=max(tin,a);tout=min(tout,b);
        }
        if(abs(dzr)<1e-8){
            if(lz<-0.4||lz>0.4){tin=1e30;tout=-1e30;}
        }else{
            float a=(-0.4-lz)/dzr,b=(0.4-lz)/dzr;
            if(a>b){float tmp=a;a=b;b=tmp;}
            tin=max(tin,a);tout=min(tout,b);
        }
        if(tin<tout&&tout>0.0){
            if(tin<0.0)tin=0.0;
            if(tin<tsh){
                vec3 hp=vec3(x0,y0,z0)+tin*d-shpos;
                float alx=hp.x*cs-hp.z*ss;
                float alz=hp.x*ss+hp.z*cs;
                vec3 col;
                if(alx>=-0.2&&alx<=0.2&&hp.y>=-0.8&&hp.y<=-0.4&&alz>=-0.6&&alz<=-0.2){
                    uvec4 f=texelFetch(u_sface,ivec2(8,8),0);
                    col=vec3(float(f.r),float(f.g),float(f.b));
                }else if(hp.y>-0.3){
                    col=vec3(190.0);
                }else{
                    col=vec3(235.0);
                }
                tsh=tin;shc=col;
            }
        }
    }

//@DYN_BEGIN@
    /* ===== 动态实例：跟羊一个骨架——开射线时先把每个实例的包围盒扫一遍，命中时刻和颜色一次算准 =====
       标志 0：朝向是 90° 整数倍，CPU 已预烘，R=单位阵，走老路（跟无旋转版逐像素相同）。
       标志 1：任意轴。世界 AABB 由 CPU 按 |M|·半边长算好（最大胀 √3 倍），先打盒；进了盒把射线
       绕模型中心转进模型空间，局部 DDA 跟老路一模一样。刚体旋转不改长度，t 仍是世界 t。 */
    float dvt=1e30;                  // 动态实例命中时刻（别叫 tdy：那是上面 DDA 的 y 轴步长）
    vec3 dcol=vec3(0.0);
    int dface=0;
    int dfree=0;                     // 赢的那个实例是不是自由旋转
    vec3 dnorm=vec3(0.0);            // 自由旋转的世界法线：命中时转好，光照直接用
    for(int i=0;i<u_dn;i++){
        vec4 A=texelFetch(u_dins,ivec2(6*i+0,0),0);
        vec4 B=texelFetch(u_dins,ivec2(6*i+1,0),0);
        vec4 C=texelFetch(u_dins,ivec2(6*i+2,0),0);
        vec4 D=texelFetch(u_dins,ivec2(6*i+3,0),0);
        vec4 E=texelFetch(u_dins,ivec2(6*i+4,0),0);
        vec4 F=texelFetch(u_dins,ivec2(6*i+5,0),0);
        vec3 O=A.xyz;float vk=A.w;
        vec3 Eb=B.xyz;int zo=int(B.w);
        int pw=int(C.x);vec3 Sz=C.yzw;
        int fr=int(F.y);
        float tan_=-1e30,taf=1e30,tbn=-1e30,tbf=1e30,tcn=-1e30,tcf=1e30;
        if(d.x!=0.0){float a=(O.x-ex)/d.x,c=(O.x+Eb.x-ex)/d.x;tan_=min(a,c);taf=max(a,c);}
        if(d.y!=0.0){float a=(O.y-ey)/d.y,c=(O.y+Eb.y-ey)/d.y;tbn=min(a,c);tbf=max(a,c);}
        if(d.z!=0.0){float a=(O.z-ez)/d.z,c=(O.z+Eb.z-ez)/d.z;tcn=min(a,c);tcf=max(a,c);}
        float tn=max(max(tan_,tbn),tcn),tf=min(min(taf,tbf),tcf);
        if(!(tf>tn+1e-6)||tf<=0.0)continue;                 // 这条射线根本不进这个实例的包围盒
        float tcur=(tn>0.0)?tn:0.0;                          // 相机在盒子里就从 0 开始走
        vec3 vp,vd;
        mat3 Rm=mat3(1.0);
        if(fr==0){
            vp=(vec3(ex,ey,ez)-O)*vk;vd=d*vk;
        }else{
            vec3 rel=vec3(ex,ey,ez)-(O+Eb*0.5);              // 绕模型中心转：AABB 中心就是旋转中心
            // mat3 构造按列填：R 的三列 = (R00,R10,R20),(R01,R11,R21),(R02,R12,R22)
            Rm=mat3(vec3(D.x,D.w,E.z),vec3(D.y,E.x,E.w),vec3(D.z,E.y,F.x));
            vp=(Rm*rel+Sz*0.5)*vk;vd=(Rm*d)*vk;
        }
        int mx=int(Sz.x*vk+0.5),my=int(Sz.y*vk+0.5),mz=int(Sz.z*vk+0.5);
        if(fr!=0){
            // 旋转后世界 AABB 比模型盒大：射线进 AABB 的点往往还在模型盒外，
            // 直接起步会第一步就出界。这里在模型空间再夹一次 slab，把起步 t 推到真正进模型盒的时刻
            float mn2=0.0,mf2=1e30;
            if(vd.x!=0.0){float a=(0.0-vp.x)/vd.x,c=(float(mx)-vp.x)/vd.x;mn2=max(mn2,min(a,c));mf2=min(mf2,max(a,c));}
            if(vd.y!=0.0){float a=(0.0-vp.y)/vd.y,c=(float(my)-vp.y)/vd.y;mn2=max(mn2,min(a,c));mf2=min(mf2,max(a,c));}
            if(vd.z!=0.0){float a=(0.0-vp.z)/vd.z,c=(float(mz)-vp.z)/vd.z;mn2=max(mn2,min(a,c));mf2=min(mf2,max(a,c));}
            if(!(mf2>mn2+1e-6)||mf2<=0.0)continue;
            tcur=max(tcur,mn2);
        }
        vec3 pp=vp+(tcur+1e-5)*vd;
        int lx=int(floor(pp.x)),ly=int(floor(pp.y)),lz=int(floor(pp.z));
        int slx=(vd.x>0.0)?1:-1,sly=(vd.y>0.0)?1:-1,slz=(vd.z>0.0)?1:-1;
        float sx=(vd.x!=0.0)?1.0/abs(vd.x):1e30;
        float sy=(vd.y!=0.0)?1.0/abs(vd.y):1e30;
        float sz=(vd.z!=0.0)?1.0/abs(vd.z):1e30;
        float ltx=1e30,lty=1e30,ltz=1e30;
        if(vd.x!=0.0)ltx=tcur+abs(float(lx+((vd.x>0.0)?1:0))-pp.x)*sx;
        if(vd.y!=0.0)lty=tcur+abs(float(ly+((vd.y>0.0)?1:0))-pp.y)*sy;
        if(vd.z!=0.0)ltz=tcur+abs(float(lz+((vd.z>0.0)?1:0))-pp.z)*sz;
        for(int j=0;j<96;j++){
            if(lx<0||ly<0||lz<0||lx>=mx||ly>=my||lz>=mz)break;
            uint cid=texelFetch(u_models,ivec3(lx,ly,lz+zo),0).r;
            if(cid!=0u){
                /* 三个轴的进入时刻，最大的就是真正进来的面。轴平行的分量不算：d.x==0 时
                   ltx-sx 是 1e30-1e30=0，直接拿来当 th 会让整屏都命中在 t=0 */
                float th=-1e30;int fa=0;
                if(vd.x!=0.0){th=ltx-sx;fa=0;}
                if(vd.y!=0.0){float ay_=lty-sy;if(ay_>th){th=ay_;fa=1;}}
                if(vd.z!=0.0){float az_=ltz-sz;if(az_>th){th=az_;fa=2;}}
                if(th>=-1e29&&th<dvt){
                    uvec4 pc=texelFetch(u_pal,ivec2(int(cid),pw),0);
                    dcol=vec3(float(pc.r),float(pc.g),float(pc.b));
                    dvt=th;dface=fa;dfree=fr;
                    if(fr!=0){                               // 模型空间面法线转回世界：n_world = Rᵀ·n_local
                        vec3 nl=vec3((fa==0)?-float(slx):0.0,(fa==1)?-float(sly):0.0,(fa==2)?-float(slz):0.0);
                        dnorm=transpose(Rm)*nl;
                    }
                }
                break;
            }
            if(ltx<lty){
                if(ltx<ltz){lx+=slx;ltx+=sx;}else{lz+=slz;ltz+=sz;}
            }else{
                if(lty<ltz){ly+=sly;lty+=sy;}else{lz+=slz;ltz+=sz;}
            }
        }
    }
//@DYN_END@

    int ix=int(floor(x0)),iy=int(floor(y0)),iz=int(floor(z0));
    int g16x=0,g16y=0,g16z=0;
    float t16x=0.0,t16y=0.0,t16z=0.0;
    bool e16=false;
    float t1x=1e30,t1y=1e30,t1z=1e30;
    if(u_skip!=0){
        g16x=(ix-u_off.x)>>4;g16y=iy>>4;g16z=(iz-u_off.y)>>4;
        int b16x=u_off.x+((g16x+bx1)<<4);
        int b16y=(g16y+by1)<<4;
        int b16z=u_off.y+((g16z+bz1)<<4);
        if(d.x!=0.0)t1x=abs(float(ix+bx1)-x0)*tdx;
        if(d.y!=0.0)t1y=abs(float(iy+by1)-y0)*tdy;
        if(d.z!=0.0)t1z=abs(float(iz+bz1)-z0)*tdz;
        if(d.x!=0.0)t16x=abs(float(b16x)-x0)*tdx;
        if(d.y!=0.0)t16y=abs(float(b16y)-y0)*tdy;
        if(d.z!=0.0)t16z=abs(float(b16z)-z0)*tdz;
        e16=ray_box(ix,iy,iz);
    }else{
        if(d.x!=0.0)t1x=abs(float(ix+bx1)-x0)*tdx;
        if(d.y!=0.0)t1y=abs(float(iy+by1)-y0)*tdy;
        if(d.z!=0.0)t1z=abs(float(iz+bz1)-z0)*tdz;
    }

    int g4x=(ix-u_off.x)>>2,g4y=iy>>2,g4z=(iz-u_off.y)>>2;   // B：4³ 块跳跃，维护到下一块边界的时刻
    float t4x=1e30,t4y=1e30,t4z=1e30;
    if(d.x!=0.0)t4x=abs(float(u_off.x+((g4x+bx1)<<2))-x0)*tdx;
    if(d.y!=0.0)t4y=abs(float((g4y+by1)<<2)-y0)*tdy;
    if(d.z!=0.0)t4z=abs(float(u_off.y+((g4z+bz1)<<2))-z0)*tdz;

    float acc_r=0.0,acc_g=0.0,acc_b=0.0,acc_a=0.0;
    float tmin=FARFOG;
    float tcell=0.0;
    int face=0;
    int cg4=-1;uvec2 cm4=uvec2(0u,0u);
    int steps=0;
    int hvid=-1;
    bool landed=false;                            // 静态实例 miss 落到包围盒出口格：下一轮跳过步进，直接判这一格
    int lbid=-1;                                  // 上一个贴过的自定义方块，跨多格的块只在最外面贴一次

    for(int it=0;it<MAXIT;it++){
        steps=it+1;
        if(cg4<0){                                     // 只有跨块/跳跃后掩码才作废重取；同一块内的单格步进不再每步重算 qi0
            int cqx=ix-u_off.x,cqy=iy,cqz=iz-u_off.y;
            cg4=((cqx>>2)*MY+(cqy>>2))*MZ+(cqz>>2);
            cm4=block_mask(cqx>>2,cqy>>2,cqz>>2);
        }
        if(!landed&&u_skip!=0&&e16){
            float tj=t16x;
            if(t16y<tj)tj=t16y;
            if(t16z<tj)tj=t16z;
            if(tj>FARFOG)break;
            float bx=x0+tj*d.x,by=y0+tj*d.y,bz=z0+tj*d.z;
            face=-1;
            // 跨越轴走整数边界落地：|坐标|≥2048 时 float32 间距是 2^-12，边界-1e-4 会被舍入回旧盒→原地死跳
            if(t16x>tj+1e-5)ix=int(floor(bx));else{face=0;int q16x=u_off.x+((((ix-u_off.x)>>4)+stx)<<4);ix=(stx>0)?q16x:(q16x+15);bx=float((stx>0)?ix:ix+1);}
            if(t16y>tj+1e-5)iy=int(floor(by));else{int q16y=((iy>>4)+sty)<<4;if(face<0)face=1;iy=(sty>0)?q16y:(q16y+15);by=float((sty>0)?iy:iy+1);}
            if(t16z>tj+1e-5)iz=int(floor(bz));else{int q16z=u_off.y+((((iz-u_off.y)>>4)+stz)<<4);if(face<0)face=2;iz=(stz>0)?q16z:(q16z+15);bz=float((stz>0)?iz:iz+1);}
            if(face<0)face=0;
            g16x=(ix-u_off.x)>>4;g16y=iy>>4;g16z=(iz-u_off.y)>>4;
            if(d.x!=0.0)t1x=tj+abs(float(ix+bx1)-bx)*tdx;
            if(d.y!=0.0)t1y=tj+abs(float(iy+by1)-by)*tdy;
            if(d.z!=0.0)t1z=tj+abs(float(iz+bz1)-bz)*tdz;
            int nb16x=u_off.x+((g16x+bx1)<<4);
            int nb16y=(g16y+by1)<<4;
            int nb16z=u_off.y+((g16z+bz1)<<4);
            if(d.x!=0.0)t16x=tj+abs(float(nb16x)-bx)*tdx;
            if(d.y!=0.0)t16y=tj+abs(float(nb16y)-by)*tdy;
            if(d.z!=0.0)t16z=tj+abs(float(nb16z)-bz)*tdz;
            e16=ray_box(ix,iy,iz);
            g4x=(ix-u_off.x)>>2;g4y=iy>>2;g4z=(iz-u_off.y)>>2;
            if(d.x!=0.0)t4x=tj+abs(float(u_off.x+((g4x+bx1)<<2))-bx)*tdx;
            if(d.y!=0.0)t4y=tj+abs(float((g4y+by1)<<2)-by)*tdy;
            if(d.z!=0.0)t4z=tj+abs(float(u_off.y+((g4z+bz1)<<2))-bz)*tdz;
            tcell=tj;cg4=-1;
        }else if(!landed&&cg4>=0&&(cm4.x|cm4.y)==0u){      // B：整个 4³ 块全空，一步跨到块外，省掉中间 3 次逐格
            float tj=t4x;
            if(t4y<tj)tj=t4y;
            if(t4z<tj)tj=t4z;
            if(tj>FARFOG)break;
            float bx=x0+tj*d.x,by=y0+tj*d.y,bz=z0+tj*d.z;
            face=-1;
            int nbx=u_off.x+((g4x+bx1)<<2),nby=(g4y+by1)<<2,nbz=u_off.y+((g4z+bz1)<<2);
            if(t4x<=tj+1e-5){face=0;ix=(d.x>0.0)?nbx:(nbx-1);bx=float(nbx);}else{ix=int(floor(bx));}   // 跨越轴走整数边界，浮点+1e-4 会推不过去→原地死跳
            if(t4y<=tj+1e-5){if(face<0)face=1;iy=(d.y>0.0)?nby:(nby-1);by=float(nby);}else{iy=int(floor(by));}
            if(t4z<=tj+1e-5){if(face<0)face=2;iz=(d.z>0.0)?nbz:(nbz-1);bz=float(nbz);}else{iz=int(floor(bz));}
            if(d.x!=0.0)t1x=tj+abs(float(ix+bx1)-bx)*tdx;
            if(d.y!=0.0)t1y=tj+abs(float(iy+by1)-by)*tdy;
            if(d.z!=0.0)t1z=tj+abs(float(iz+bz1)-bz)*tdz;
            g4x=(ix-u_off.x)>>2;g4y=iy>>2;g4z=(iz-u_off.y)>>2;
            if(d.x!=0.0)t4x=tj+abs(float(u_off.x+((g4x+bx1)<<2))-bx)*tdx;
            if(d.y!=0.0)t4y=tj+abs(float((g4y+by1)<<2)-by)*tdy;
            if(d.z!=0.0)t4z=tj+abs(float(u_off.y+((g4z+bz1)<<2))-bz)*tdz;
            tcell=tj;cg4=-1;
        }else if(landed){
            landed=false;
        }else{
            bool jumped=false;   // C/D 跳完不再步进：落地那一格必须自己送去底部判定，否则每次跳都漏掉一格
            if(u_pyron!=0){                      // D：金字塔。粗层存保守下界，还要减掉"当前点到格心"的距离才安全
                vec3 pp=vec3(x0+tcell*d.x,y0+tcell*d.y,z0+tcell*d.z);
                int c16x=(ix-u_off.x)>>4,c16y=iy>>4,c16z=(iz-u_off.y)>>4;
                vec3 cc=vec3(float(u_off.x+(c16x<<4)+8),float((c16y<<4)+8),float(u_off.y+(c16z<<4)+8));
                float q=float(texelFetch(u_pyr16,ivec3(c16z,c16y,c16x),0).r)*(8.0/255.0);
                float jp=q-length(pp-cc)-0.6;
                if(jp<1.0){                      // 16 格层不够就换 4 格层，它离格心近得多
                    int c4x=(ix-u_off.x)>>2,c4y=iy>>2,c4z=(iz-u_off.y)>>2;
                    cc=vec3(float(u_off.x+(c4x<<2)+2),float((c4y<<2)+2),float(u_off.y+(c4z<<2)+2));
                    q=float(texelFetch(u_pyr4,ivec3(c4z,c4y,c4x),0).r)*(8.0/255.0);
                    jp=q-length(pp-cc)-0.6;
                }
                if(jp>0.9){
                    float tn=tcell+jp;
                    float bx2=x0+tn*d.x,by2=y0+tn*d.y,bz2=z0+tn*d.z;
                    int nx2=int(floor(bx2)),ny2=int(floor(by2)),nz2=int(floor(bz2));
                    if(nx2>=u_off.x&&nx2<u_off.x+WX&&ny2>=0&&ny2<WY&&nz2>=u_off.y&&nz2<u_off.y+WZ){
                        if(nx2!=ix||ny2!=iy||nz2!=iz){
                        ix=nx2;iy=ny2;iz=nz2;
                        if(d.x!=0.0)t1x=tn+abs(float(ix+bx1)-bx2)*tdx;
                        if(d.y!=0.0)t1y=tn+abs(float(iy+by1)-by2)*tdy;
                        if(d.z!=0.0)t1z=tn+abs(float(iz+bz1)-bz2)*tdz;
                        g4x=(ix-u_off.x)>>2;g4y=iy>>2;g4z=(iz-u_off.y)>>2;
                        if(d.x!=0.0)t4x=tn+abs(float(u_off.x+((g4x+bx1)<<2))-bx2)*tdx;
                        if(d.y!=0.0)t4y=tn+abs(float((g4y+by1)<<2)-by2)*tdy;
                        if(d.z!=0.0)t4z=tn+abs(float(u_off.y+((g4z+bz1)<<2))-bz2)*tdz;
                        if(u_skip!=0){
                            g16x=(ix-u_off.x)>>4;g16y=iy>>4;g16z=(iz-u_off.y)>>4;
                            int nb16x=u_off.x+((g16x+bx1)<<4);
                            int nb16y=(g16y+by1)<<4;
                            int nb16z=u_off.y+((g16z+bz1)<<4);
                            if(d.x!=0.0)t16x=tn+abs(float(nb16x)-bx2)*tdx;
                            if(d.y!=0.0)t16y=tn+abs(float(nb16y)-by2)*tdy;
                            if(d.z!=0.0)t16z=tn+abs(float(nb16z)-bz2)*tdz;
                            e16=ray_box(ix,iy,iz);
                        }
                        if(u_stat!=0)atomicAdd(stat[5],1u);
                        if(d.x!=0.0)t1x=abs(float(ix+bx1)-x0)*tdx;   // t1 改从相机原点算，跟逐格路径同一个公式，浮点上才不会有微差
                        if(d.y!=0.0)t1y=abs(float(iy+by1)-y0)*tdy;
                        if(d.z!=0.0)t1z=abs(float(iz+bz1)-z0)*tdz;
                        int fa=-1;float tc=-1e30;                            // 落地格的入口面：各轴出口减一格
                        if(d.x!=0.0){tc=t1x-tdx;fa=0;}
                        if(d.y!=0.0&&t1y-tdy>tc){tc=t1y-tdy;fa=1;}
                        if(d.z!=0.0&&t1z-tdz>tc){tc=t1z-tdz;fa=2;}
                        tcell=tc;face=fa;
                        cg4=-1;jumped=true;                  // 掩码作废，直接落到下面判这一格是实心还是空
                        }
                    }
                }
            }
            if(u_sdfon!=0){                      // C：距离场安全跳跃，sd 是格心到最近实体的距离
                float sd=float(texelFetch(u_sdf,ivec3(iz-u_off.y,iy,ix-u_off.x),0).r)*(8.0/255.0);
                float jump=sd-1.5;               // 余量 1.5 = 格子半径 0.5 + 半对角 0.87 +chamfer 误差余量：sd 量的是格心到最近实体格心的距离，射线可能在格里任意位置
                if(jump>0.6){
                    float tn=tcell+jump;
                    float bx2=x0+tn*d.x,by2=y0+tn*d.y,bz2=z0+tn*d.z;
                    int nx2=int(floor(bx2)),ny2=int(floor(by2)),nz2=int(floor(bz2));
                    if(nx2>=u_off.x&&nx2<u_off.x+WX&&ny2>=0&&ny2<WY&&nz2>=u_off.y&&nz2<u_off.y+WZ){
                        if(nx2!=ix||ny2!=iy||nz2!=iz){   // 落在同一格＝没前进，必须交回逐格步进，不然原地跳到步数上限（就是那些天空色小点）
                        ix=nx2;iy=ny2;iz=nz2;    // 跳完把各路边界时刻全部重算，跟 SKIP16 落地一个套路
                        if(d.x!=0.0)t1x=tn+abs(float(ix+bx1)-bx2)*tdx;
                        if(d.y!=0.0)t1y=tn+abs(float(iy+by1)-by2)*tdy;
                        if(d.z!=0.0)t1z=tn+abs(float(iz+bz1)-bz2)*tdz;
                        g4x=(ix-u_off.x)>>2;g4y=iy>>2;g4z=(iz-u_off.y)>>2;
                        if(d.x!=0.0)t4x=tn+abs(float(u_off.x+((g4x+bx1)<<2))-bx2)*tdx;
                        if(d.y!=0.0)t4y=tn+abs(float((g4y+by1)<<2)-by2)*tdy;
                        if(d.z!=0.0)t4z=tn+abs(float(u_off.y+((g4z+bz1)<<2))-bz2)*tdz;
                        if(u_skip!=0){
                            g16x=(ix-u_off.x)>>4;g16y=iy>>4;g16z=(iz-u_off.y)>>4;
                            int nb16x=u_off.x+((g16x+bx1)<<4);
                            int nb16y=(g16y+by1)<<4;
                            int nb16z=u_off.y+((g16z+bz1)<<4);
                            if(d.x!=0.0)t16x=tn+abs(float(nb16x)-bx2)*tdx;
                            if(d.y!=0.0)t16y=tn+abs(float(nb16y)-by2)*tdy;
                            if(d.z!=0.0)t16z=tn+abs(float(nb16z)-bz2)*tdz;
                            e16=ray_box(ix,iy,iz);
                        }
                        if(d.x!=0.0)t1x=abs(float(ix+bx1)-x0)*tdx;   // t1 改从相机原点算，跟逐格路径同一个公式，浮点上才不会有微差
                        if(d.y!=0.0)t1y=abs(float(iy+by1)-y0)*tdy;
                        if(d.z!=0.0)t1z=abs(float(iz+bz1)-z0)*tdz;
                        int fa=-1;float tc=-1e30;                            // 落地格的入口面：各轴出口减一格
                        if(d.x!=0.0){tc=t1x-tdx;fa=0;}
                        if(d.y!=0.0&&t1y-tdy>tc){tc=t1y-tdy;fa=1;}
                        if(d.z!=0.0&&t1z-tdz>tc){tc=t1z-tdz;fa=2;}
                        tcell=tc;face=fa;
                        cg4=-1;jumped=true;                  // 掩码作废，直接落到下面判这一格是实心还是空
                        }
                    }
                }
            }            if(!jumped){
                int axs;
                if(t1x<t1y){
                    if(t1x<t1z){ix+=stx;t1x=abs(float(ix+bx1)-x0)*tdx;axs=0;}
                    else{iz+=stz;t1z=abs(float(iz+bz1)-z0)*tdz;axs=2;}
                }else{
                    if(t1y<t1z){iy+=sty;t1y=abs(float(iy+by1)-y0)*tdy;axs=1;}
                    else{iz+=stz;t1z=abs(float(iz+bz1)-z0)*tdz;axs=2;}
                }
                face=axs;
                if(min(min(t1x,t1y),t1z)>FARFOG)break;
                bool ch=false;                          // 只有刚走的那根轴可能跨 4³/16³ 边界，另外两根不用查
                if(axs==0){
                    if(((ix-u_off.x)>>2)!=g4x){g4x=(ix-u_off.x)>>2;t4x=abs(float(u_off.x+((g4x+bx1)<<2))-x0)*tdx;cg4=-1;}   // g4 跟 u_skip 解耦：关掉 16 跳时 B 也得靠它，不然 t4 是过期值
                    if(u_skip!=0&&((ix-u_off.x)>>4)!=g16x){g16x=(ix-u_off.x)>>4;t16x=abs(float(u_off.x+((g16x+bx1)<<4))-x0)*tdx;ch=true;}
                }else if(axs==1){
                    if((iy>>2)!=g4y){g4y=iy>>2;t4y=abs(float((g4y+by1)<<2)-y0)*tdy;cg4=-1;}
                    if(u_skip!=0&&(iy>>4)!=g16y){g16y=iy>>4;t16y=abs(float((g16y+by1)<<4)-y0)*tdy;ch=true;}
                }else{
                    if(((iz-u_off.y)>>2)!=g4z){g4z=(iz-u_off.y)>>2;t4z=abs(float(u_off.y+((g4z+bz1)<<2))-z0)*tdz;cg4=-1;}
                    if(u_skip!=0&&((iz-u_off.y)>>4)!=g16z){g16z=(iz-u_off.y)>>4;t16z=abs(float(u_off.y+((g16z+bz1)<<4))-z0)*tdz;ch=true;}
                }
                if(ch&&ray_box(ix,iy,iz))continue;
                if(face==0)tcell=t1x-tdx;
                else if(face==1)tcell=t1y-tdy;
                else tcell=t1z-tdz;
            }
        }


        bool sh_ok=(tsh<1e29&&tcell>tsh);
//@DYN_BEGIN@
        sh_ok=sh_ok&&(tsh<dvt);                  // 动态实例更近就轮不到羊（标记写整行，别写进表达式里，否则不剥离时 // 会吃掉后半句）
//@DYN_END@
        if(sh_ok){
            acc_r=shc.x;acc_g=shc.y;acc_b=shc.z;acc_a=1.0;
            if(tsh<tmin)tmin=tsh;
            break;
        }

//@DYN_BEGIN@
        if(dvt<1e29&&tcell>dvt){          // 动态实例赢了：命中时刻和颜色预扫时就算准了，这里只补光照和雾
            float ndx,ndy,ndz;
            if(dfree==0){                // 90° 预烘：跟原来逐字相同的整数面法线
                ndx=float((dface==0)?-stx:0);ndy=float((dface==1)?-sty:0);ndz=float((dface==2)?-stz:0);
            }else{ndx=dnorm.x;ndy=dnorm.y;ndz=dnorm.z;}
            float br=0.45+0.55*max(0.0,ndx*u_ld.x+ndy*u_ld.y+ndz*u_ld.z);
            vec3 hp=vec3(x0,y0,z0)+dvt*d;
            int ox=int(floor(hp.x+ndx*0.5)),oy=int(floor(hp.y+ndy*0.5)),oz=int(floor(hp.z+ndz*0.5));
            float sky=15.0,blk=0.0;
            if(ox>=u_off.x&&ox<u_off.x+WX&&oy>=0&&oy<WY&&oz>=u_off.y&&oz<u_off.y+WZ){
                sky=float(texelFetch(u_light,ivec3(oz-u_off.y,oy,ox-u_off.x),0).r);
                blk=float(texelFetch(u_blight,ivec3(oz-u_off.y,oy,ox-u_off.x),0).r);
            }
            br*=0.45+0.55*(max(sky,blk)/15.0);
            float fog=(dvt-FOG0)*FOGK;
            if(fog<0.0)fog=0.0;else if(fog>1.0)fog=1.0;
            float r2=dcol.x*br*(1.0-fog)+140.0*fog;
            float g2=dcol.y*br*(1.0-fog)+200.0*fog;
            float b2=dcol.z*br*(1.0-fog)+245.0*fog;
            float w=1.0-acc_a;                // 动态实例整块不透明：半透明会让这格反复命中它自己
            acc_r+=r2*w;acc_g+=g2*w;acc_b+=b2*w;acc_a+=w;
            if(dvt<tmin)tmin=dvt;
            break;
        }
//@DYN_END@

        int qx=ix-u_off.x,qy=iy,qz=iz-u_off.y;
        if(qy<0||qy>=WY||qx<0||qx>=WX||qz<0||qz>=WZ){cg4=-1;continue;}
        int qi=((qx>>2)*MY+(qy>>2))*MZ+(qz>>2);
        if(qi!=cg4){cg4=qi;cm4=block_mask(qx>>2,qy>>2,qz>>2);}    // 块掩码先查 LDS
        int qb=(qx&3)+4*(qy&3)+16*(qz&3);
        if((((qb<32)?cm4.x:cm4.y)>>uint(qb&31)&1u)==0u)continue;

        uint vid=texelFetch(u_w3d,ivec3(iz-u_off.y,iy,ix-u_off.x),0).r;
        hvid=int(vid);
        int nx=(face==0)?-stx:0;
        int ny=(face==1)?-sty:0;
        int nz=(face==2)?-stz:0;
        float t=0.0,u=0.0,v=0.0;
        float r=0.0,g=0.0,b=0.0,fal=1.0;
        int inst=0;
        int iid=0;
//@INS_BEGIN@
        if(u_insn!=0)iid=int(texelFetch(u_iid,ivec3(iz-u_off.y,iy,ix-u_off.x),0).r);
        if(iid>0){
            /* ===== 模型实例：先跳到包围盒，再在模型的体素里走同一套 DDA ===== */
            inst=1;
            int mi0=4*(iid-1);
            ivec2 mi=ivec2(mi0&1023,mi0>>10);          // 表也是 1024 宽铺的，跟 BTAB 一个套路
            vec4 i0=texelFetch(u_mins,mi,0),i1=texelFetch(u_mins,mi+ivec2(1,0),0),i2=texelFetch(u_mins,mi+ivec2(2,0),0);
            vec3 O=i0.xyz+vec3(float(u_off.x),0.0,float(u_off.y)),Eb=i1.xyz;   // MINS 存窗口局部原点，世界射线要加窗口偏移
            float vk=i2.z;                             // 每格切几刀：模型体素边长 = 1/vk 格
            int zo=int(i2.x),pw=int(i2.y);
            float tan=-1e30,taf=1e30,tbn=-1e30,tbf=1e30,tcn=-1e30,tcf=1e30;
            if(d.x!=0.0){float a=(O.x-ex)/d.x,c=(O.x+Eb.x-ex)/d.x;tan=min(a,c);taf=max(a,c);}
            if(d.y!=0.0){float a=(O.y-ey)/d.y,c=(O.y+Eb.y-ey)/d.y;tbn=min(a,c);tbf=max(a,c);}
            if(d.z!=0.0){float a=(O.z-ez)/d.z,c=(O.z+Eb.z-ez)/d.z;tcn=min(a,c);tcf=max(a,c);}
            float tn=max(max(tan,tbn),tcn),tf=min(min(taf,tbf),tcf);
            float tcur=(tn>tcell)?tn:tcell;
            int ax=-1;
            if(tf>tcur+1e-6){
                vec3 vp=(vec3(x0,y0,z0)-O)*vk,vd=d*vk;   // 体素空间：位置按 vk 放大，t 还是世界 t
                vec3 pp=vp+(tcur+1e-5)*vd;        // 往前蹭一丁点：正好从包围盒面上进时 floor 会掉到 -1，那一列就漏了
                int lx=int(floor(pp.x)),ly=int(floor(pp.y)),lz=int(floor(pp.z));
                int mx=int(Eb.x*vk+0.5),my=int(Eb.y*vk+0.5),mz=int(Eb.z*vk+0.5);
                int slx=(vd.x>0.0)?1:-1,sly=(vd.y>0.0)?1:-1,slz=(vd.z>0.0)?1:-1;
                float sx=(vd.x!=0.0)?1.0/abs(vd.x):1e30;
                float sy=(vd.y!=0.0)?1.0/abs(vd.y):1e30;
                float sz=(vd.z!=0.0)?1.0/abs(vd.z):1e30;
                float ltx=1e30,lty=1e30,ltz=1e30;
                if(vd.x!=0.0)ltx=tcur+abs(float(lx+((vd.x>0.0)?1:0))-pp.x)*sx;
                if(vd.y!=0.0)lty=tcur+abs(float(ly+((vd.y>0.0)?1:0))-pp.y)*sy;
                if(vd.z!=0.0)ltz=tcur+abs(float(lz+((vd.z>0.0)?1:0))-pp.z)*sz;
                for(int j=0;j<96;j++){
                    if(lx<0||ly<0||lz<0||lx>=mx||ly>=my||lz>=mz)break;
                    uint cid=texelFetch(u_models,ivec3(lx,ly,lz+zo),0).r;
                    if(cid!=0u){
                        uvec4 pc=texelFetch(u_pal,ivec2(int(cid),pw),0);
                        r=float(pc.r);g=float(pc.g);b=float(pc.b);fal=float(pc.a)/255.0;
                        float ax_=ltx-sx,ay_=lty-sy,az_=ltz-sz;      // 三个轴的进入时刻，最大的那个就是真正进来的面
                        t=ax_;ax=0;
                        if(vd.y!=0.0&&ay_>t){t=ay_;ax=1;}
                        if(vd.z!=0.0&&az_>t){t=az_;ax=2;}
                        nx=(ax==0)?-slx:0;ny=(ax==1)?-sly:0;nz=(ax==2)?-slz:0;
                        face=ax;
                        break;
                    }
                    if(ltx<lty){
                        if(ltx<ltz){lx+=slx;ltx+=sx;}else{lz+=slz;ltz+=sz;}
                    }else{
                        if(lty<ltz){ly+=sly;lty+=sy;}else{lz+=slz;ltz+=sz;}
                    }
                }
            }
            if(ax<0){                       // 从形状旁边擦过去了：一步落到包围盒出口，别一格一格往回退
                float tj=(tf>tcell)?tf:tcell+1e-4;
                if(tj>FARFOG)break;
                float bx=x0+tj*d.x,by=y0+tj*d.y,bz=z0+tj*d.z;
                face=-1;
                // 出口轴踩在格面上，按边界整数落格；直接 floor(tf 处坐标) 会落回盒内/靠浮点误差落错格
                if(taf<=tf+1e-5){if(face<0)face=0;int nb=(stx>0)?int(O.x+Eb.x):int(O.x);ix=(stx>0)?nb:(nb-1);bx=float(nb);}else{ix=int(floor(bx));}
                if(tbf<=tf+1e-5){if(face<0)face=1;int nb=(sty>0)?int(O.y+Eb.y):int(O.y);iy=(sty>0)?nb:(nb-1);by=float(nb);}else{iy=int(floor(by));}
                if(tcf<=tf+1e-5){if(face<0)face=2;int nb=(stz>0)?int(O.z+Eb.z):int(O.z);iz=(stz>0)?nb:(nb-1);bz=float(nb);}else{iz=int(floor(bz));}
                if(face<0)face=0;
                if(d.x!=0.0)t1x=tj+abs(float(ix+bx1)-bx)*tdx;
                if(d.y!=0.0)t1y=tj+abs(float(iy+by1)-by)*tdy;
                if(d.z!=0.0)t1z=tj+abs(float(iz+bz1)-bz)*tdz;
                g4x=(ix-u_off.x)>>2;g4y=iy>>2;g4z=(iz-u_off.y)>>2;
                if(d.x!=0.0)t4x=tj+abs(float(u_off.x+((g4x+bx1)<<2))-bx)*tdx;
                if(d.y!=0.0)t4y=tj+abs(float((g4y+by1)<<2)-by)*tdy;
                if(d.z!=0.0)t4z=tj+abs(float(u_off.y+((g4z+bz1)<<2))-bz)*tdz;
                if(u_skip!=0){
                    g16x=(ix-u_off.x)>>4;g16y=iy>>4;g16z=(iz-u_off.y)>>4;
                    int nb16x=u_off.x+((g16x+bx1)<<4);
                    int nb16y=(g16y+by1)<<4;
                    int nb16z=u_off.y+((g16z+bz1)<<4);
                    if(d.x!=0.0)t16x=tj+abs(float(nb16x)-bx)*tdx;
                    if(d.y!=0.0)t16y=tj+abs(float(nb16y)-by)*tdy;
                    if(d.z!=0.0)t16z=tj+abs(float(nb16z)-bz)*tdz;
                    e16=ray_box(ix,iy,iz);
                }
                tcell=tj;cg4=-1;landed=true;     // 下一轮别再步进一格，直接把出口格送去底部判定
                continue;
            }
        }else
//@INS_END@
        {
        int bid=int(texelFetch(u_bid,ivec3(iz-u_off.y,iy,ix-u_off.x),0).r);   // 这一格属于哪个自定义方块
        if(bid>0&&bid==lbid)continue;                    // 块跨好几格：已经在它最外层贴过了，别在内部反复叠面
        lbid=bid;
        vec3 bo=vec3(float(ix),float(iy),float(iz)),bs=vec3(1.0);   // 块的原点、块的三轴边长
        if(bid>0){
            int ti=2*(bid-1);ivec2 tij=ivec2(ti&1023,ti>>10);   // 表铺成 1024 宽：单边太宽会超显卡纹理上限，读回来全是 0
            vec4 e0=texelFetch(u_btab,tij,0);
            vec4 e1=texelFetch(u_btab,tij+ivec2(1,0),0);
            bo=e0.xyz;bs=e1.xyz;
        }
        if(bid>0){                                       // 任意浮点尺寸：直接跟盒求交，面可以落在格子中间，也可以比格小留出缝
            float lx=-1e30,hx=1e30,ly=-1e30,hy=1e30,lz=-1e30,hz=1e30;
            if(d.x!=0.0){float a=(bo.x-ex)/d.x,b2=(bo.x+bs.x-ex)/d.x;lx=min(a,b2);hx=max(a,b2);}
            if(d.y!=0.0){float a=(bo.y-ey)/d.y,b2=(bo.y+bs.y-ey)/d.y;ly=min(a,b2);hy=max(a,b2);}
            if(d.z!=0.0){float a=(bo.z-ez)/d.z,b2=(bo.z+bs.z-ez)/d.z;lz=min(a,b2);hz=max(a,b2);}
            float tb=max(max(lx,ly),lz),tc=min(min(hx,hy),hz);
            if(tc<tb||tb<0.0)continue;                   // 射线从这一格的盒旁边擦过去（或者人已经站在块里）：当空格接着爬
            if(tb>=tcell){
                if(tb==lx){nx=-stx;ny=0;nz=0;face=0;}
                else if(tb==ly){nx=0;ny=-sty;nz=0;face=1;}
                else{nx=0;ny=0;nz=-stz;face=2;}
            }else tb=tcell;                              // 盒面正贴着格子入口（整格对齐那类）：取格子入口，跟老算法逐位一致
            t=tb;
            if(face==0){u=((ez+t*d.z)-bo.z)/bs.z;v=((ey+t*d.y)-bo.y)/bs.y;if(stx>0)u=1.0-u;}
            else if(face==1){u=((ex+t*d.x)-bo.x)/bs.x;v=((ez+t*d.z)-bo.z)/bs.z;}
            else{u=((ex+t*d.x)-bo.x)/bs.x;v=((ey+t*d.y)-bo.y)/bs.y;if(stz<0)u=1.0-u;}
        }else{                                           // 普通格子：面就是格面，UV 是格内 0..1
            if(face==0){
                t=t1x-tdx;
                u=((ez+t*d.z)-bo.z)/bs.z;v=((ey+t*d.y)-bo.y)/bs.y;
                if(stx>0)u=1.0-u;
            }else if(face==1){
                t=t1y-tdy;
                u=((ex+t*d.x)-bo.x)/bs.x;v=((ez+t*d.z)-bo.z)/bs.z;
            }else{
                t=t1z-tdz;
                u=((ex+t*d.x)-bo.x)/bs.x;v=((ey+t*d.y)-bo.y)/bs.y;
                if(stz<0)u=1.0-u;
            }
        }
        int tface=face*2+((((face==0)?nx:((face==1)?ny:nz))<0)?1:0);   // 六面：0=+X,1=-X,2=+Y,3=-Y,4=+Z,5=-Z
        int bl=int(vid)*6+tface;
        float lodf=0.0;
        if(u_mip!=0){
            // 每像素的射线锥在命中点覆盖世界宽度 t/fl；再除入射角余弦换成表面上的步长
            float fp=t/u_fl;
            float cn=abs((face==0)?d.x:((face==1)?d.y:d.z));
            if(cn<0.08)cn=0.08;                      // 极掠射封顶，避免一路掉到 1×1
            float eu=(face==0)?bs.z:bs.x;            // 该面沿 u 的世界边长（格，自定义尺寸同样适用）
            float ev=(face==0)?bs.y:((face==1)?bs.z:bs.y);   // 沿 v 的世界边长
            float tex=max(fp*16.0/(eu*cn),fp*16.0/(ev*cn));  // 一个像素跨了多少纹素
            if(tex>1.0)lodf=log2(tex);
            if(lodf>4.0)lodf=4.0;
        }
        int l0=int(floor(lodf));
        float fr=lodf-float(l0);
        int s0=16>>l0;
        int tx=int(u*float(s0));if(tx<0)tx=0;else if(tx>=s0)tx=s0-1;
        int ty=int(v*float(s0));if(ty<0)ty=0;else if(ty>=s0)ty=s0-1;
        int tl0=bl+l0*u_txn;                         // 图块号：仍是 原层号 + lod*基础层数
        int ax0=(tl0&(TEXCOLS-1))*16,ay0=(tl0>>TEXSHIFT)*16;
        vec4 c=vec4(texelFetch(u_tex,ivec2(ax0+tx,ay0+ty),0));
        if(fr>0.001&&l0<4){                          // 三线性：两级 mip 之间按小数位混合
            int l1=l0+1,s1=16>>l1;
            int x1=int(u*float(s1));if(x1<0)x1=0;else if(x1>=s1)x1=s1-1;
            int y1=int(v*float(s1));if(y1<0)y1=0;else if(y1>=s1)y1=s1-1;
            int tl1=bl+l1*u_txn;
            int ax1=(tl1&(TEXCOLS-1))*16,ay1=(tl1>>TEXSHIFT)*16;
            c=mix(c,vec4(texelFetch(u_tex,ivec2(ax1+x1,ay1+y1),0)),fr);
        }
        r=c.r;g=c.g;b=c.b;fal=c.a/255.0;
        }
        float br=0.45+0.55*max(0.0,float(nx)*u_ld.x+float(ny)*u_ld.y+float(nz)*u_ld.z);
        vec3 h=vec3(ex+t*d.x,ey+t*d.y,ez+t*d.z);
        int ox,oy,oz;
        if(inst!=0){                        // 模型的面可能落在格子中间：按命中点往外推半格定"受光的邻格"，整格对齐时跟 ix+nx 完全相同
            ox=int(floor(h.x+float(nx)*0.5));
            oy=int(floor(h.y+float(ny)*0.5));
            oz=int(floor(h.z+float(nz)*0.5));
        }else{ox=ix+nx;oy=iy+ny;oz=iz+nz;}
        float sky=15.0,blk=0.0;
        if(ox>=u_off.x&&ox<u_off.x+WX&&oy>=0&&oy<WY&&oz>=u_off.y&&oz<u_off.y+WZ){
            sky=float(texelFetch(u_light,ivec3(oz-u_off.y,oy,ox-u_off.x),0).r);
            blk=float(texelFetch(u_blight,ivec3(oz-u_off.y,oy,ox-u_off.x),0).r);
        }
        float light=max(sky,blk);
        br*=0.45+0.55*(light/15.0);
        if(u_ao!=0&&vid!=16u&&vid!=17u&&vid!=18u){
            int ax=0;
            float f1=0.0,f2=0.0;
            if(face==0){ax=0;f1=h.y-float(iy);f2=h.z-float(iz);}
            else if(face==1){ax=1;f1=h.x-float(ix);f2=h.z-float(iz);}
            else{ax=2;f1=h.x-float(ix);f2=h.y-float(iy);}
            if(f1<0.0)f1=0.0;else if(f1>1.0)f1=1.0;
            if(f2<0.0)f2=0.0;else if(f2>1.0)f2=1.0;
            vec3 bpos=vec3(float(ox),float(oy),float(oz));          // AO 一律按格算：按整块面插值会把角落遮蔽摊到整个象限，成大块黑斑
            vec3 tv1,tv2;
            if(ax==0){tv1=vec3(0.0,1.0,0.0);tv2=vec3(0.0,0.0,1.0);}
            else if(ax==1){tv1=vec3(1.0,0.0,0.0);tv2=vec3(0.0,0.0,1.0);}
            else{tv1=vec3(1.0,0.0,0.0);tv2=vec3(0.0,1.0,0.0);}
            br*=0.55+0.45*(ao_face(bpos,bpos,tv1,tv2,f1,f2)/3.0);
        }
        if(vid==18u){br=1.0;r=255.0;g=150.0;b=40.0;}
        else if(vid==17u){br=1.0;r=min(255.0,r+40.0);g=min(255.0,g+20.0);}
        float fog=(t-FOG0)*FOGK;
        if(fog<0.0)fog=0.0;else if(fog>1.0)fog=1.0;
        float r2=r*br*(1.0-fog)+140.0*fog;
        float g2=g*br*(1.0-fog)+200.0*fog;
        float b2=b*br*(1.0-fog)+245.0*fog;
        float alpha=fal;                         // 地形取图集 alpha，模型取调色板 alpha，两条路都在上面填好了
        if(vid==16u)alpha=0.6;
        else if(vid==18u)alpha=alpha*0.85;
        if(alpha>0.0){
            float w=alpha*(1.0-acc_a);
            acc_r+=r2*w;acc_g+=g2*w;acc_b+=b2*w;acc_a+=w;
            if(t<tmin)tmin=t;
            if(acc_a>=0.95)break;
        }
    }

    vec3 col;
    if(u_stat!=0){
        if(acc_a<0.01){atomicAdd(stat[2],uint(steps));atomicAdd(stat[3],1u);}
        else{atomicAdd(stat[0],uint(steps));atomicAdd(stat[1],1u);}
    }
    if(acc_a<0.01)col=vec3(140.0,200.0,245.0);
    else col=vec3(acc_r,acc_g,acc_b)/acc_a;
    col=clamp(floor(col),0.0,255.0);
    if(acc_a<0.01){col=vec3(140.0,200.0,245.0);tmin=FARFOG;}
            imageStore(img_out,ivec2(px,py),vec4(col/255.0,tmin/FARFOG));
        }
        barrier();                               // 整组都读完 sh_batch 再抢下一批
    }
    if(tid==0){                                  // 队列自复位：所有工作组都抢空后，最后一个退出的把计数器清回 0
        uint d=atomicAdd(work[1],1u);
        if(d==u_wg-1u){atomicExchange(work[0],0u);atomicExchange(work[1],0u);}
    }
}
