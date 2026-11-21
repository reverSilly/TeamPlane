from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

router = APIRouter(prefix="/api/settings", tags=["settings"])


def ctx(request: Request):
    return request.app.state.ctx


@router.get("")
def read_settings(request: Request) -> dict[str, Any]:
    """当前生效的模型路由与网页偏好（Key 只回显末四位）。"""
    return ctx(request).app_settings.view()


@router.patch("/model")
def save_model_settings(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    """改网关 / 模型 / Key / 回落。缺省的字段不动，显式 null 的 Key 表示清空。"""
    return {"model": ctx(request).app_settings.save_model(payload)}


@router.patch("/general")
def save_general_settings(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    return {"general": ctx(request).app_settings.save_general(payload)}


@router.post("/model/test")
def test_model_settings(request: Request) -> dict[str, Any]:
    """真发一次很小的请求。失败时把模型/网关的原始报错返回，不吞掉。"""
    return ctx(request).app_settings.test_model()
