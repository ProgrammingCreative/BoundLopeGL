# -*- coding: utf-8 -*-
"""BoundLopeGL 扩展示例：自动发现，写 def register(api): ... 就会被加载。

热重载：按 F7（或 F5，或 --watch 下保存文件）重载扩展；api.state 跨重载保留。
"""


def register(api):
    api.state.setdefault('frames', 0)

    @api.on_frame
    def tick(dt, engine, api):
        api.state['frames'] += 1

    @api.on_key
    def key(key, engine, api):
        # 只记录最后一次按键，别在每帧里刷屏
        api.state['last_key'] = int(key)

    @api.command('frames')
    def get_frames():
        return api.state.get('frames', 0)

    api.log('已加载：按 F7 热重载，F5 连同 shader 一起重载；state 会保留')


def unload(api):
    api.log('已卸载')
