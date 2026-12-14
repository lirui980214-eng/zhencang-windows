# -*- coding: utf-8 -*-
"""AI 引擎接口，挂在 /api/pulse/engines 下：列表、开关、连接信息、测试连接。"""
from fastapi import APIRouter, Body, Request

import pulse


def build_router(check_auth, data_dir_fn):
    router = APIRouter(prefix="/api/pulse", tags=["pulse"])
    pulse.init(data_dir_fn())

    @router.get("/engines")
    def api_engines(request: Request):
        check_auth(request)
        return _engines_payload()

    @router.post("/engines")
    def api_engines_set(request: Request, payload: dict = Body(default=None)):
        check_auth(request)
        payload = payload or {}
        if isinstance(payload.get("engines"), dict):
            pulse.set_engines(payload["engines"])
        return _engines_payload()

    @router.post("/engines/config")
    def api_engine_config(request: Request, payload: dict = Body(...)):
        """保存某个引擎的接口地址、密钥、模型。密钥只落在本机。"""
        check_auth(request)
        engine = str((payload or {}).get("id") or "")
        if engine not in pulse.HOMES:
            raise _bad("没有这个引擎")
        pulse.set_conn(engine, payload.get("conn") or {})
        return _engines_payload()

    @router.post("/engines/test")
    def api_engine_test(request: Request, payload: dict = Body(...)):
        """发一句话确认能通。要等引擎回话，最长约两分钟。"""
        check_auth(request)
        engine = str((payload or {}).get("id") or "")
        ok, model, error = pulse.test(engine)
        return {"ok": ok, "model": model, "error": error, "engines": pulse.engines_view()}

    def _engines_payload():
        c = pulse.cfg()
        # 列表给前端渲染，偏好单独放 prefs；两边都叫 engines 会互相覆盖
        conn = {}
        for eid in pulse.HOMES:
            conn[eid] = {k: v for k, v in pulse._conn(eid).items() if k != "key"}   # 密钥不回传给页面
            conn[eid]["hasKey"] = bool(pulse._conn(eid).get("key"))
        return {"ok": True, "engines": pulse.engines_view(),
                "prefs": c["engines"], "conn": conn, "active": pulse.active_engine()}

    return router


def _bad(msg):
    from fastapi import HTTPException
    return HTTPException(400, msg)
