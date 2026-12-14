# -*- mode: python ; coding: utf-8 -*-
# 帧藏 客户端打包配置：服务端 loader.py 全量打包，web 前端随包进 _internal\web，
# lx-sources 与 tools 由 Inno Setup 安装脚本单独投放，不进 _internal。

from PyInstaller.utils.hooks import collect_all

_datas = [('web', 'web'), ('data/anime_yh', 'data/anime_yh'),
                # 腾空间规则库是运行时读的，必须跟着包进 _internal\disk\
          ('disk/rules_win.json', 'disk')]
_binaries = []
_hiddenimports = [
    'cache_gc',
    'clean_api',
    'disk_api',
    'disk',
    'disk.config',
    'disk.boundary',
    'disk.scan',
    'disk.tier',
    'disk.gate',
    'disk.discover',
    # AI 引擎：判断（pulse）+ 接口（pulse_api）
    'pulse',
    'pulse_api',
    'ds_gateway',
    'multipart',
    'python_multipart',
    # 内置助手：routers/agent.py 静态 import，这里再兜一层，防止分析漏掉子模块
    'agent',
    'agent.api',
    'agent.core',
    'agent.groups',
    'agent.llm',
    'agent.secrets',
    'agent.tools',
    'routers.agent',
    'uvicorn.logging',
    'uvicorn.loops.auto',
    'uvicorn.loops.asyncio',
    'uvicorn.protocols.http.auto',
    'uvicorn.protocols.http.h11_impl',
    'uvicorn.protocols.http.httptools_impl',
    'uvicorn.protocols.websockets.auto',
    'uvicorn.protocols.websockets.websockets_impl',
    'uvicorn.lifespan.on',
    'uvicorn.lifespan.off',
]
# yt-dlp 的站点插件多为动态导入；curl_cffi / imageio-ffmpeg 还携带 DLL 和
# ffmpeg 可执行文件。完整收集，避免安装到客户电脑后出现缺模块或不能下载视频。
for _pkg in ('yt_dlp', 'curl_cffi', 'imageio_ffmpeg'):
    _d, _b, _h = collect_all(_pkg)
    _datas += _d
    _binaries += _b
    _hiddenimports += _h

a = Analysis(
    ['loader.py'],
    pathex=[],
    binaries=_binaries,
    datas=_datas,
    hiddenimports=_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # 只删「开发期才用」的包：测试框架、文档工具、数据分析库。
        # tkinter 不能删——动漫播放条（anime_bar / anime_mpv）还在用。
        # setuptools / distutils 也不能删：PyInstaller 会把它们别名到 _vendor 下，
        # 排除后会报 Target module already imported as ExcludedModule。
        'unittest', 'test', 'pydoc', 'doctest', 'lib2to3',
        'pandas', 'matplotlib', 'scipy', 'IPython', 'jupyter', 'notebook',
        'pytest', 'sphinx', 'sphinxcontrib',
        'numpy.f2py', 'numpy.distutils',
    ],
    noarchive=False,
    optimize=2,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='ZhenCangServer',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # UPX 关掉：onedir 里上千个 pyd/dll 每次启动都要现场解压，
    # 冷启动被拖到 80 秒（源码版只要 1 秒）。不压体积换启动速度，杀软误报也少。
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['web\\ZhenCang.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='ZhenCang',
)
