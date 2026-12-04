"""租约分配领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.services.base import BaseModuleService

# 已办结/已完成的租约状态：这些租约不能再次移交。
LEASE_DONE_STATUSES = ("已确认", "已完成")
# 受理结果枚举（同时写入批量移交表与排空清单）。
HANDOFF_DISPATCHED = "已派单待接班"
HANDOFF_ACCEPTED = "接班已确认"
HANDOFF_COMPLETED_FIRST = "原租约已办结"
HANDOFF_BLOCKED = "重复移交拦截"
HANDOFF_STALE_RECEIPT = "迟到完成回执忽略"
HANDOFF_LATE_ACCEPT = "接班答复迟到"


class LeaseService(BaseModuleService):
    def after_create(self, entry):
        from app.store import store
        ttype = entry.get("任务类型", "")
        for row in store.rows("quota"):
            if row.get("配额名称", "") == ttype:
                rem = int(row.get("剩余额度", 0))
                if rem <= 0:
                    entry["abnormal"] = True
                    entry["附注"] = "配额已用完"
                else:
                    row["剩余额度"] = str(rem - 1)
                break

    def after_action(self, entry, action):
        from app.store import store
        if action == "回收确认" or entry.get("status") == "已撤回":
            dr = store.rows("deadletter")
            did = max((int(r.get("id", 0)) for r in dr), default=0) + 1
            dr.append({"id": did, "死信编号": f"DL-{entry['id']}",
                "原始队列": entry.get("任务类型", ""), "失败原因": "租约超时未确认",
                "重投次数": 0, "负责人": entry.get("负责人", ""), "附注": "",
                "status": "草稿", "pending": True, "abnormal": True})
    MODULE = "lease"
    ENTITY = "租约"
    OPERATION_TERM = "租约确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["租约编号", "任务类型", "分配时间", "过期时间", "负责人", "附注"]
    REQUIRED_FIELDS = ["租约编号", "任务类型", "分配时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"租约确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    # ---- 批量移交相关领域操作：须在调用方持有的写事务内运行 ----

    def find_by_lease_no(self, lease_no: str) -> dict | None:
        from app.store import store
        return next(
            (row for row in store.rows(self.MODULE) if row.get("租约编号") == lease_no),
            None,
        )

    def is_completed(self, lease: dict) -> bool:
        """已办结（含原执行器完成回执）的租约不得重复移交。"""
        return lease.get("status") in LEASE_DONE_STATUSES or bool(lease.get("已完成"))

    def is_locked_elsewhere(self, lease: dict, batch_no: str) -> bool:
        """租约已被另一批移交派单且尚未回到终态：跨批重复移交拦截。"""
        lock = lease.get("移交锁定")
        return bool(lock) and lock.get("批次编号") != batch_no and not lock.get("终态")

    def is_handed_off(self, lease: dict) -> bool:
        """租约已被接班执行器实际接走（终态），不得再次移交。"""
        return bool((lease.get("移交锁定") or {}).get("已接班"))

    def mark_completed(self, lease: dict) -> None:
        """原执行器完成回执：租约办结，释放移交锁定。"""
        lease["status"] = "已完成"
        lease["pending"] = False
        lease["已完成"] = True
        lease["移交锁定"] = None

    def mark_dispatched(self, lease: dict, batch_no: str, successor: str) -> None:
        """批量移交派单：登记在途移交锁定，原负责人保留直至接班确认。"""
        lease["移交锁定"] = {
            "批次编号": batch_no,
            "拟接班人": successor,
            "终态": False,
        }

    def apply_acceptance(self, lease: dict, successor: str, credential: str = "") -> None:
        """接班确认受理：负责人改写为实际接班人，移交锁定落终态。"""
        lock = lease.get("移交锁定") or {}
        lease["负责人"] = successor
        lease["实际接班人"] = successor
        lease["接班凭据"] = credential or lease.get("接班凭据", "")
        lease["移交锁定"] = {**lock, "批次编号": lock.get("批次编号", ""),
                            "拟接班人": successor, "终态": True, "已接班": True}

    def attach_credential(self, lease: dict, credential: str) -> None:
        """接班执行器补报原接收凭据。"""
        lease["接班凭据"] = credential
