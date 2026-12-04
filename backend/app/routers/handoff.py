"""优雅停服批量移交接口。

固定路径优先于通用资源路由注册：批量提交、逐条接班确认、迟到完成回执、
单独重提、接收凭据补报、重新打开批次。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.schemas import ActionResult
from app.services import SERVICES

router = APIRouter(prefix="/api/handoff", tags=["批量移交"])


class HandoffItem(BaseModel):
    租约编号: str
    拟接班人: str


class BatchPayload(BaseModel):
    批次编号: str
    原负责人: str
    停服记录id: int | None = None
    附注: str | None = None
    移交项: list[HandoffItem] = Field(default_factory=list)


class LeaseRefPayload(BaseModel):
    租约编号: str
    拟接班人: str | None = None
    接班执行器: str | None = None
    接班凭据: str | None = None
    执行器: str | None = None
    迟到: bool = False


class RetryPayload(BaseModel):
    批次编号: str
    租约编号: str
    拟接班人: str | None = None


class CredentialPayload(BaseModel):
    租约编号: str
    接班执行器: str | None = None
    接班凭据: str


def _service():
    return SERVICES["handoff"]


@router.post("/batches", response_model=ActionResult)
def submit_batch(payload: BatchPayload) -> ActionResult:
    entry, message = _service().submit_batch(payload.model_dump())
    return ActionResult(ok=entry is not None, message=message, entry=entry)


@router.post("/accept", response_model=ActionResult)
def accept_takeover(payload: LeaseRefPayload) -> ActionResult:
    entry, message = _service().accept_takeover(payload.model_dump(exclude_none=True))
    return ActionResult(ok=entry is not None, message=message, entry=entry)


@router.post("/stale-completion", response_model=ActionResult)
def stale_completion(payload: LeaseRefPayload) -> ActionResult:
    entry, message = _service().stale_completion(payload.model_dump(exclude_none=True))
    return ActionResult(ok=entry is not None, message=message, entry=entry)


@router.post("/retry", response_model=ActionResult)
def retry_single(payload: RetryPayload) -> ActionResult:
    entry, message = _service().retry_single(payload.model_dump(exclude_none=True))
    return ActionResult(ok=entry is not None, message=message, entry=entry)


@router.post("/credential", response_model=ActionResult)
def report_credential(payload: CredentialPayload) -> ActionResult:
    entry, message = _service().report_credential(payload.model_dump(exclude_none=True))
    return ActionResult(ok=entry is not None, message=message, entry=entry)


@router.get("/batches/{batch_no}")
def reopen_batch(batch_no: str) -> dict[str, Any]:
    batch = _service().reopen_batch(batch_no)
    if batch is None:
        return {"ok": False, "message": f"移交批次 {batch_no} 不存在", "entry": None}
    return {"ok": True, "message": "批次已重新打开", "entry": batch}
