"""机理智枢：LLM 供应商管理与用量统计（仅管理员）。

安全约定：
- **key 只写不读**：响应里只有 ``api_key_set``（是否已配置）与掩码，
  绝不回传明文或密文；
- 只有管理员可以增删改供应商与查看全站用量；
- 连通性测试真实发一次最小请求并写回 ``last_check_*``。
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.core.patch import apply_patch
from app.core.security import require_admin
from app.core.time import iso_utc
from app.db import get_session
from app.models import LLMProvider, TokenUsage, User
from app.models.user import utcnow
from app.services.llm import gateway
from app.services.llm.security import (
    UnsafeBaseURLError,
    encrypt_secret,
    mask_secret,
    validate_base_url,
)

logger = logging.getLogger(__name__)

router = APIRouter()


class ProviderCreate(BaseModel):
    """创建供应商。``api_key`` 为空表示"沿用原值"。"""

    name: str = Field(min_length=1, max_length=120)
    base_url: str = Field(min_length=1, max_length=500)
    api_key: str = Field(default="", max_length=500)
    model_fast: str = ""
    model_standard: str = ""
    model_pro: str = ""
    embedding_model: str = ""
    input_price_per_mtok: float = 0.0
    output_price_per_mtok: float = 0.0
    is_enabled: bool = True
    is_default: bool = False


class ProviderUpdate(BaseModel):
    """局部更新供应商：只改显式传入的字段。"""

    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    base_url: Optional[str] = Field(default=None, min_length=1, max_length=500)
    api_key: Optional[str] = Field(default=None, max_length=500)
    model_fast: Optional[str] = None
    model_standard: Optional[str] = None
    model_pro: Optional[str] = None
    embedding_model: Optional[str] = None
    input_price_per_mtok: Optional[float] = None
    output_price_per_mtok: Optional[float] = None
    is_enabled: Optional[bool] = None
    is_default: Optional[bool] = None


def _checked_base_url(raw: str) -> str:
    """校验 base_url，拒绝内网/回环/元数据地址（防 SSRF）。"""
    try:
        return validate_base_url(raw)
    except UnsafeBaseURLError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


def payload(provider: LLMProvider) -> dict:
    """对外视图：永不包含密钥本体。"""
    return {
        "id": provider.id,
        "name": provider.name,
        "base_url": provider.base_url,
        "api_key_set": bool(provider.api_key_encrypted),
        "api_key_masked": mask_secret(provider.api_key_encrypted),
        "model_fast": provider.model_fast,
        "model_standard": provider.model_standard,
        "model_pro": provider.model_pro,
        "embedding_model": provider.embedding_model,
        "input_price_per_mtok": float(provider.input_price_per_mtok or 0),
        "output_price_per_mtok": float(provider.output_price_per_mtok or 0),
        "is_enabled": provider.is_enabled,
        "is_default": provider.is_default,
        "last_check_at": iso_utc(provider.last_check_at),
        "last_check_ok": provider.last_check_ok,
        "last_check_error": provider.last_check_error,
        "created_at": iso_utc(provider.created_at),
    }


def _clear_other_defaults(session: Session, keep_id: Optional[int]) -> None:
    """保证同一时间只有一个默认供应商。"""
    rows = list(
        session.exec(
            select(LLMProvider).where(LLMProvider.is_default == True)  # noqa: E712
        ).all()
    )
    for row in rows:
        if keep_id is None or row.id != keep_id:
            row.is_default = False
            session.add(row)


@router.get("/admin/llm/providers", summary="列出 LLM 供应商")
def list_providers(
    session: Session = Depends(get_session),
    admin: User = Depends(require_admin),
) -> dict:
    """列出全部供应商（不含密钥）。"""
    rows = list(
        session.exec(select(LLMProvider).order_by(LLMProvider.id.asc())).all()  # type: ignore[attr-defined]
    )
    return {"count": len(rows), "providers": [payload(row) for row in rows]}


@router.post("/admin/llm/providers", summary="新增 LLM 供应商")
def create_provider(
    body: ProviderCreate,
    session: Session = Depends(get_session),
    admin: User = Depends(require_admin),
) -> dict:
    """新增供应商；密钥立即加密落库，响应只回掩码。"""
    provider = LLMProvider(
        name=body.name,
        base_url=_checked_base_url(body.base_url),
        api_key_encrypted=encrypt_secret(body.api_key),
        model_fast=body.model_fast,
        model_standard=body.model_standard,
        model_pro=body.model_pro,
        embedding_model=body.embedding_model,
        input_price_per_mtok=body.input_price_per_mtok,
        output_price_per_mtok=body.output_price_per_mtok,
        is_enabled=body.is_enabled,
        is_default=body.is_default,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    # 默认标记只能有一个：先在同一事务里清掉旧默认并 flush，再插入新行，
    # 不能先 commit 再清，否则并发创建会留下两个 default。
    if body.is_default:
        _clear_other_defaults(session, None)
        session.flush()
    session.add(provider)
    session.commit()
    session.refresh(provider)
    return payload(provider)


@router.patch("/admin/llm/providers/{provider_id}", summary="更新 LLM 供应商")
def update_provider(
    provider_id: int,
    body: ProviderUpdate,
    session: Session = Depends(get_session),
    admin: User = Depends(require_admin),
) -> dict:
    """局部更新供应商；``api_key`` 留空/不传表示不修改已保存的密钥。"""
    provider = session.get(LLMProvider, provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="供应商不存在")

    data = body.model_dump(exclude_unset=True)
    if data.get("api_key"):
        provider.api_key_encrypted = encrypt_secret(data.pop("api_key"))
    else:
        data.pop("api_key", None)
    if "base_url" in data:
        data["base_url"] = _checked_base_url(data["base_url"])
    # 先把旧默认清掉并 flush，再落 is_default=True；与创建走同一事务语义。
    if data.get("is_default"):
        _clear_other_defaults(session, provider.id)
        session.flush()
    # 供应商的所有可更新列都是 NOT NULL；name/base_url 等显式 null 必须 422，
    # 不能被 SQLite 的 NOT NULL 约束兜成一个 500 或误报的 409。
    apply_patch(provider, data)
    provider.updated_at = utcnow()
    session.add(provider)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="供应商配置冲突，请刷新后重试") from None
    session.refresh(provider)
    return payload(provider)


@router.delete("/admin/llm/providers/{provider_id}", summary="删除 LLM 供应商")
def delete_provider(
    provider_id: int,
    session: Session = Depends(get_session),
    admin: User = Depends(require_admin),
) -> dict:
    """删除供应商配置（用量记录保留，provider_id 置空）。"""
    provider = session.get(LLMProvider, provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="供应商不存在")
    session.delete(provider)
    session.commit()
    return {"deleted": provider_id}


@router.post("/admin/llm/providers/{provider_id}/test", summary="测试供应商连通性")
def test_provider(
    provider_id: int,
    session: Session = Depends(get_session),
    admin: User = Depends(require_admin),
) -> dict:
    """真实发一次最小请求，返回结果与错误信息。"""
    provider = session.get(LLMProvider, provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="供应商不存在")
    from app.services.llm.async_bridge import run_async

    ok = run_async(gateway.test_connectivity(session, provider))
    return {
        "provider_id": provider.id,
        "ok": ok,
        "checked_at": iso_utc(provider.last_check_at),
        "error": provider.last_check_error,
    }


@router.get("/admin/llm/usage", summary="用量统计（按天/模型聚合）")
def usage_report(
    days: int = Query(default=30, ge=1, le=365),
    session: Session = Depends(get_session),
    admin: User = Depends(require_admin),
) -> dict:
    """按天与按模型聚合 token 与成本，并给出总计。

    聚合在 SQLite 里完成，不再把 365 天的全部行读进 Python 再累加。
    """
    since = utcnow() - timedelta(days=days)

    def _day_rows():
        day_col = func.date(TokenUsage.created_at)
        return session.exec(
            select(
                day_col,
                func.count(),
                func.coalesce(func.sum(TokenUsage.prompt_tokens), 0),
                func.coalesce(func.sum(TokenUsage.completion_tokens), 0),
                func.coalesce(func.sum(TokenUsage.cost_usd), 0),
            )
            .where(TokenUsage.created_at >= since)
            .group_by(day_col)
            .order_by(day_col)
        ).all()

    def _model_rows():
        model_col = func.coalesce(TokenUsage.model, "unknown")
        return session.exec(
            select(
                model_col,
                func.count(),
                func.coalesce(func.sum(TokenUsage.prompt_tokens), 0),
                func.coalesce(func.sum(TokenUsage.completion_tokens), 0),
                func.coalesce(func.sum(TokenUsage.cost_usd), 0),
            )
            .where(TokenUsage.created_at >= since)
            .group_by(model_col)
        ).all()

    by_day = [
        {
            "date": str(day or "unknown"),
            "calls": int(calls),
            "prompt_tokens": int(prompt),
            "completion_tokens": int(completion),
            "cost_usd": round(float(cost or 0), 8),
        }
        for day, calls, prompt, completion, cost in _day_rows()
    ]
    by_model = [
        {
            "model": str(model or "unknown"),
            "calls": int(calls),
            "prompt_tokens": int(prompt),
            "completion_tokens": int(completion),
            "cost_usd": round(float(cost or 0), 8),
        }
        for model, calls, prompt, completion, cost in _model_rows()
    ]
    total_prompt = sum(row["prompt_tokens"] for row in by_model)
    total_completion = sum(row["completion_tokens"] for row in by_model)
    total_cost = sum(row["cost_usd"] for row in by_model)
    total_calls = sum(row["calls"] for row in by_model)
    return {
        "days": days,
        "totals": {
            "calls": total_calls,
            "prompt_tokens": total_prompt,
            "completion_tokens": total_completion,
            "tokens": total_prompt + total_completion,
            "cost_usd": round(total_cost, 8),
        },
        "by_day": by_day,
        "by_model": sorted(by_model, key=lambda item: item["cost_usd"], reverse=True),
    }


@router.get("/admin/llm/status", summary="当前生效的供应商")
def provider_status(
    session: Session = Depends(get_session),
    admin: User = Depends(require_admin),
) -> dict:
    """返回 gateway 实际会使用的供应商来源（db / env / 未配置），不泄露密钥。"""
    try:
        provider = gateway.resolve_provider(session)
    except gateway.NoProviderConfigured as exc:
        return {"configured": False, "reason": str(exc)}
    return {
        "configured": True,
        "source": provider.source,
        "name": provider.name,
        "base_url": provider.base_url,
        "models": {
            "fast": provider.model_fast,
            "standard": provider.model_standard,
            "pro": provider.model_pro,
        },
        "embedding_model": provider.embedding_model,
    }


__all__ = ["router"]
