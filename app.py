"""帧藏 · 服务端入口

启动：  python -m uvicorn app:app --host 127.0.0.1 --port 8848
客户端：loader.py 调本模块的 app

结构：
  zc_core.py   共享层（app 实例、路径、鉴权、跨板块工具）
  routers/     按板块拆分的路由，本文件只负责装配与启动初始化
"""
from zc_core import app  # noqa: F401  app 实例在共享层创建（含静态目录挂载、鉴权中间件）
from zc_core import *  # noqa: F401,F403  启动初始化要用共享层的配置与工具

from routers import auth, docs, film, items, license, media, music, proxy, settings, video
from routers import agent as agent_router

for _m in (license, auth, media, items, docs, settings, music, video, film, proxy, agent_router):
    app.include_router(_m.router)

# ---------------------------------------------------------------- 动漫网页版
# 影视-动漫副标签改成自建页面：数据经 anime_web 调本机桥组件直取明文，播放走官方解析链，
# 全程在 DOM 内，可随板块布局、可缩放，不再有原生窗口。
try:
    from anime_web import register_anime
    register_anime(app)
except Exception as _anime_err:
    print(f"[anime] 网页版注册失败：{_anime_err}", flush=True)


# ---------------------------------------------------------------- 启动初始化
try:
    _ensure_lib_dirs()      # 全新安装先别让 素材库 是空的，否则上传/下载第一步就 Errno 2
except Exception:
    pass

if CLIENT_MODE and not db.has_schema():
    db.init_db()    # 客户端第一次启动：给空库把表建好
    print("[client] 已初始化本地库", flush=True)

# 客户端：给授权中心报个到（没配中心 / 断网都静默跳过，绝不挡人用）
if CLIENT_MODE:
    try:
        center_client.start()
    except Exception:
        pass

# ---------------------------------------------------------------- 多用户启动初始化
if MULTI_USER:
    authmod.init()
    _admin_user, _admin_pwd = authmod.ensure_admin()
    if _admin_pwd:
        print(f"[auth] 已创建管理员 {_admin_user['username']}，初始密码见 data/admin_password.txt",
              flush=True)
    else:
        print(f"[auth] 管理员已存在：{_admin_user['username'] if _admin_user else 'admin'}", flush=True)

# ---------------------------------------------------------------- 影视宿主窗口预热
# 开机就在后台把 抖音/B站/红果 的宿主窗口拉起来（不显示）。用户点副标签时只是把已经
# 载好的窗口贴进板块，不再等「spawn 进程 + 冷启动 WebView2 + 整站加载」。
# 网页版没有宿主窗口（浏览器里起不了进程），只在客户端里预热
if CLIENT_MODE and os.name == "nt" and os.path.isfile(BILI_EXE):
    _bili_warm_start()
