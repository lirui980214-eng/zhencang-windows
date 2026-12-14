"""帧藏路由 · 授权 / 更新

从 app.py 拆出，装饰器由 @app.* 改为 @router.*；本板块专用工具与常量就近放在本文件。
"""
from fastapi import APIRouter

from zc_core import *  # noqa: F401,F403

router = APIRouter()


class _KeyIn(BaseModel):
    key: str = ""


@router.get("/license")
def page_license():
    return FileResponse(os.path.join(db.WEB_DIR, "license.html"))


@router.get("/api/license/status")
def api_license_status():
    return {"ok": True, "status": licensemod.status(), "client": CLIENT_MODE,
            "version": licensemod.APP_VERSION}


@router.post("/api/license/activate")
def api_license_activate(body: _KeyIn):
    r = licensemod.activate(body.key)
    _LIC_CACHE["v"] = None
    # 卡密本身无效时 activate 只回 ok/msg，不带 status，这里补一次当前状态
    st = r.get("status") or licensemod.status()
    return {"ok": r["ok"], "msg": r["msg"], "status": st}
