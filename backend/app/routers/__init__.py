"""业务路由汇总：固定路径的批量移交路由先注册，通用资源路由兜底。"""
from __future__ import annotations

from app.routers import handoff, resource

ROUTERS = [handoff, resource]
