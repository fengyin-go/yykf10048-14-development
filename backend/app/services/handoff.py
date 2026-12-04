"""优雅停服批量移交领域服务。

租约分配逐条受理批量移交表中的接替请求，并把每份租约的受理结果回写排空清单。
关键约束：
- 批量提交按批次编号幂等，重复提交只认每份租约原来的移交结果；
- 已办结租约不再向新执行器派发；
- 已被接班或在其它批次在途的租约触发重复移交拦截，不能再次派单；
- 接班确认逐条受理，移交结果逐项保留原负责人与实际接班人；
- 迟到完成回执不得覆盖已经接班的租约；
- 重新打开同一批可逐条查看与原租约关联的接替结果，并单独重提未转走租约。

事务约定：store.edit(module) 只持久化当前 module 的快照，因此 handoff、lease、
drain 三个模块的写入分别放在各自的事务里，顺序为 handoff → lease → drain。
"""
from __future__ import annotations

from typing import Any, Callable

from app.services.base import BaseModuleService
from app.services.lease import (
    HANDOFF_ACCEPTED,
    HANDOFF_BLOCKED,
    HANDOFF_COMPLETED_FIRST,
    HANDOFF_DISPATCHED,
    HANDOFF_LATE_ACCEPT,
    HANDOFF_STALE_RECEIPT,
    LeaseService,
)
from app.store import store

# 终态受理结果：进入这些结果的租约不会再次派单。
TERMINAL_RESULTS = {HANDOFF_ACCEPTED, HANDOFF_COMPLETED_FIRST}
# 允许单独重提的未转走结果（接班答复迟到仍属接班成功，不在此列）。
RETRIABLE_RESULTS = {HANDOFF_DISPATCHED, HANDOFF_BLOCKED, HANDOFF_STALE_RECEIPT}


class HandoffService(BaseModuleService):
    MODULE = "handoff"
    ENTITY = "批量移交表"
    OPERATION_TERM = "移交确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["批次编号", "原负责人", "停服记录", "提交次数", "附注"]
    REQUIRED_FIELDS = ["批次编号", "原负责人"]
    STATUS_ORDER = ["待确认", "已确认"]
    ACTION_RULES = {"移交确认": "已确认"}
    NEGATIVE_ACTIONS: list[str] = []

    # ------------------------------------------------------------------
    # 批量提交
    # ------------------------------------------------------------------
    def submit_batch(self, payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        batch_no = str(payload.get("批次编号") or "").strip()
        owner = str(payload.get("原负责人") or "").strip()
        drain_id = payload.get("停服记录id")
        requests = payload.get("移交项") or []
        if not batch_no or not owner:
            return None, "缺少批次编号或原负责人"
        if not requests:
            return None, "移交项为空，无法批量移交"

        lease_svc = LeaseService()
        lease_ops: list[Callable[[dict], None]] = []

        with store.edit(self.MODULE):
            rows = store.rows(self.MODULE)
            existing = next((r for r in rows if r.get("批次编号") == batch_no), None)
            if existing is not None:
                # 幂等：重复提交原移交表，只认每份租约原来的移交结果。
                existing["提交次数"] = int(existing.get("提交次数", 1)) + 1
                return existing, "重复提交原移交表，沿用每份租约原来的移交结果"

            items: list[dict[str, Any]] = []
            for req in requests:
                lease_no = str(req.get("租约编号") or "").strip()
                successor = str(req.get("拟接班人") or "").strip()
                lease = lease_svc.find_by_lease_no(lease_no)
                item = {
                    "租约编号": lease_no,
                    "租约id": lease.get("id") if lease else None,
                    "原负责人": owner,
                    "拟接班人": successor,
                    "实际接班人": "",
                    "受理结果": "",
                    "说明": "",
                    "接班凭据": "",
                    "迟到": False,
                    "abnormal": False,
                }
                if lease is None:
                    item["受理结果"] = HANDOFF_BLOCKED
                    item["说明"] = "原租约不存在，不予派单"
                    item["abnormal"] = True
                elif lease_svc.is_completed(lease):
                    # L1 已办结：不向新执行器派发。
                    item["受理结果"] = HANDOFF_COMPLETED_FIRST
                    item["实际接班人"] = "—（原租约已办结，未派发）"
                    item["说明"] = "原租约在移交前已办结，跳过派单"
                elif lease_svc.is_handed_off(lease):
                    # 已实际接班的租约（如 L2）不能重复移交、不再次派出。
                    item["受理结果"] = HANDOFF_BLOCKED
                    item["实际接班人"] = lease.get("实际接班人", "")
                    item["说明"] = "租约已由接班执行器接走，重复移交拦截，不再次派单"
                    item["abnormal"] = True
                elif lease_svc.is_locked_elsewhere(lease, batch_no):
                    # 在其它批次在途：跨批重复移交拦截。
                    item["受理结果"] = HANDOFF_BLOCKED
                    item["说明"] = "租约已在其它移交批次在途，重复移交拦截"
                    item["abnormal"] = True
                else:
                    item["受理结果"] = HANDOFF_DISPATCHED
                    item["说明"] = f"已向接班执行器 {successor} 派单，等待接班确认"
                    lease_ops.append(
                        lambda ls, bn=batch_no, sc=successor, ln=lease_no:
                        ls.mark_dispatched(ls.find_by_lease_no(ln), bn, sc)
                    )
                items.append(item)

            batch = {
                "id": max((int(r.get("id", 0)) for r in rows), default=0) + 1,
                "批次编号": batch_no,
                "停服记录id": drain_id,
                "停服记录": f"优雅停服#{drain_id}" if drain_id else "",
                "原负责人": owner,
                "status": "待确认",
                "pending": True,
                "abnormal": any(i["abnormal"] for i in items),
                "提交次数": 1,
                "附注": payload.get("附注", ""),
                "items": items,
            }
            rows.append(batch)

        self._apply_lease_ops(lease_svc, lease_ops)
        self._write_back_drain(drain_id, items)
        return batch, "批量移交表已受理，租约分配已逐条派单"

    # ------------------------------------------------------------------
    # 接班确认（逐条受理，各自回复接班结果）
    # ------------------------------------------------------------------
    def accept_takeover(self, payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        lease_no = str(payload.get("租约编号") or "").strip()
        successor = str(payload.get("拟接班人") or payload.get("接班执行器") or "").strip()
        credential = str(payload.get("接班凭据") or "").strip()
        late = bool(payload.get("迟到", False))
        if not lease_no or not successor:
            return None, "缺少租约编号或接班执行器"

        lease_svc = LeaseService()
        with store.edit(self.MODULE):
            item, batch = self._find_item(lease_no)
            if item is None:
                return None, f"租约 {lease_no} 没有在途批量移交记录"
            if item["受理结果"] == HANDOFF_ACCEPTED:
                return batch, f"租约 {lease_no} 接班确认已受理，沿用原接班结果"
            if item["拟接班人"] != successor:
                return None, f"接班执行器 {successor} 与移交表指定的 {item['拟接班人']} 不符"

            lease = lease_svc.find_by_lease_no(lease_no)
            if lease is None:
                return None, f"租约 {lease_no} 已不存在"
            if lease_svc.is_completed(lease):
                # 原执行器先行办结：接班请求不再成立。
                item["受理结果"] = HANDOFF_COMPLETED_FIRST
                item["实际接班人"] = "—（原租约已办结，未派发）"
                item["说明"] = "接班确认到达前原租约已办结"
                self._refresh_batch_status(batch)
                drain_id, drain_items = batch.get("停服记录id"), [dict(item)]
                completed_first = True
            else:
                item["受理结果"] = HANDOFF_ACCEPTED
                item["实际接班人"] = successor
                item["接班凭据"] = credential
                item["迟到"] = late
                item["说明"] = f"{successor} 已接班确认" + (
                    "（接班答复迟到，仍以实际接班为准）" if late else "")
                if late:
                    item["说明"] = HANDOFF_LATE_ACCEPT + "：" + item["说明"]
                self._refresh_batch_status(batch)
                drain_id, drain_items = batch.get("停服记录id"), [dict(item)]
                completed_first = False

        if completed_first:
            pass  # 租约已办结，无需再改负责人
        else:
            self._apply_lease_ops(lease_svc, [
                lambda ls, sc=successor, cr=credential, ln=lease_no:
                ls.apply_acceptance(ls.find_by_lease_no(ln), sc, cr)
            ])
        self._write_back_drain(drain_id, drain_items)
        return batch, f"租约 {lease_no} 已由 {successor} 接班确认"

    # ------------------------------------------------------------------
    # 原执行器迟到完成回执
    # ------------------------------------------------------------------
    def stale_completion(self, payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        lease_no = str(payload.get("租约编号") or "").strip()
        executor = str(payload.get("执行器") or "").strip()
        if not lease_no:
            return None, "缺少租约编号"

        lease_svc = LeaseService()
        lease = lease_svc.find_by_lease_no(lease_no)
        if lease is None:
            return None, f"租约 {lease_no} 不存在"

        with store.edit(self.MODULE):
            item, batch = self._find_item(lease_no)
            if item is None:
                return None, f"租约 {lease_no} 无对应移交项"

            if lease_svc.is_handed_off(lease):
                # W9 已实际接走：旧执行器的迟到完成回执不能改写接班人，L2 不再次派出。
                item["abnormal"] = True
                note = (
                    f"原执行器 {executor or item['原负责人']} 的完成回执迟到："
                    f"租约已由 {lease.get('实际接班人')} 接走，回执忽略，不重复移交"
                )
                item["说明"] = note
                if item["受理结果"] != HANDOFF_ACCEPTED:
                    item["受理结果"] = HANDOFF_STALE_RECEIPT
                self._refresh_batch_status(batch)
                drain_id, drain_items = batch.get("停服记录id"), [dict(item)]
                mark_completed = False
            else:
                # 尚未接班：原执行器先行办结，移交作废，租约不再派发。
                item["受理结果"] = HANDOFF_COMPLETED_FIRST
                item["实际接班人"] = "—（原租约已办结，未派发）"
                item["说明"] = "接班确认到达前原执行器完成回执到达，租约办结"
                self._refresh_batch_status(batch)
                drain_id, drain_items = batch.get("停服记录id"), [dict(item)]
                mark_completed = True

        if mark_completed:
            self._apply_lease_ops(lease_svc, [
                lambda ls, ln=lease_no: ls.mark_completed(ls.find_by_lease_no(ln))
            ])
        self._write_back_drain(drain_id, drain_items)
        return batch, (
            f"租约 {lease_no} 已接班，迟到完成回执已忽略"
            if not mark_completed else f"租约 {lease_no} 已由原执行器办结，移交终止"
        )

    # ------------------------------------------------------------------
    # 单独重提未转走的租约
    # ------------------------------------------------------------------
    def retry_single(self, payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        batch_no = str(payload.get("批次编号") or "").strip()
        lease_no = str(payload.get("租约编号") or "").strip()
        successor = str(payload.get("拟接班人") or "").strip()
        lease_svc = LeaseService()
        lease_ops: list[Callable[[dict], None]] = []

        with store.edit(self.MODULE):
            batch = next((r for r in store.rows(self.MODULE)
                          if r.get("批次编号") == batch_no), None)
            if batch is None:
                return None, f"移交批次 {batch_no} 不存在"
            item = next((i for i in batch.get("items", []) if i["租约编号"] == lease_no), None)
            if item is None:
                return None, f"批次 {batch_no} 中没有租约 {lease_no}"
            if item["受理结果"] in TERMINAL_RESULTS:
                return None, f"租约 {lease_no} 已办结或已接班，不能重复移交"

            lease = lease_svc.find_by_lease_no(lease_no)
            if lease is None:
                return None, f"租约 {lease_no} 不存在"
            target_successor = successor or item["拟接班人"]
            if lease_svc.is_completed(lease):
                item["受理结果"] = HANDOFF_COMPLETED_FIRST
                item["实际接班人"] = "—（原租约已办结，未派发）"
                item["说明"] = "重提前原租约已办结，跳过派单"
            elif lease_svc.is_handed_off(lease):
                item["受理结果"] = HANDOFF_BLOCKED
                item["说明"] = "租约已被接班执行器接走，重复移交拦截"
                item["abnormal"] = True
            elif lease_svc.is_locked_elsewhere(lease, batch_no):
                item["受理结果"] = HANDOFF_BLOCKED
                item["说明"] = "租约在其它批次在途，重复移交拦截"
                item["abnormal"] = True
            else:
                lease_ops.append(
                    lambda ls, bn=batch_no, sc=target_successor, ln=lease_no:
                    ls.mark_dispatched(ls.find_by_lease_no(ln), bn, sc)
                )
                item["拟接班人"] = target_successor
                item["受理结果"] = HANDOFF_DISPATCHED
                item["实际接班人"] = ""
                item["说明"] = f"单独重提：已重新向 {target_successor} 派单，等待接班确认"
                item["abnormal"] = False
                item["迟到"] = False
            batch["提交次数"] = int(batch.get("提交次数", 1)) + 1
            self._refresh_batch_status(batch)
            drain_id, drain_items = batch.get("停服记录id"), [dict(item)]

        self._apply_lease_ops(lease_svc, lease_ops)
        self._write_back_drain(drain_id, drain_items)
        return batch, f"租约 {lease_no} 已单独重提"

    # ------------------------------------------------------------------
    # 接班执行器补报原接收凭据
    # ------------------------------------------------------------------
    def report_credential(self, payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        lease_no = str(payload.get("租约编号") or "").strip()
        successor = str(payload.get("接班执行器") or "").strip()
        credential = str(payload.get("接班凭据") or "").strip()
        if not lease_no or not credential:
            return None, "缺少租约编号或接收凭据"
        lease_svc = LeaseService()
        lease = lease_svc.find_by_lease_no(lease_no)
        if lease is None:
            return None, f"租约 {lease_no} 不存在"
        if successor and lease.get("实际接班人") != successor:
            return None, f"执行器 {successor} 不是租约 {lease_no} 的实际接班人"

        with store.edit(self.MODULE):
            item, batch = self._find_item(lease_no)
            if item is None or item["受理结果"] != HANDOFF_ACCEPTED:
                return None, f"租约 {lease_no} 尚未接班，无法补报接收凭据"
            item["接班凭据"] = credential
            item["说明"] = item["说明"] + f"；已补报接收凭据：{credential}"
            drain_id, drain_items = batch.get("停服记录id"), [dict(item)]

        self._apply_lease_ops(lease_svc, [
            lambda ls, cr=credential, ln=lease_no:
            ls.attach_credential(ls.find_by_lease_no(ln), cr)
        ])
        self._write_back_drain(drain_id, drain_items)
        return batch, f"租约 {lease_no} 接收凭据已补报"

    # ------------------------------------------------------------------
    # 重新打开同一批：逐条查看与原租约关联的接替结果
    # ------------------------------------------------------------------
    def reopen_batch(self, batch_no: str) -> dict[str, Any] | None:
        lease_svc = LeaseService()
        with store.edit(self.MODULE):
            batch = next((r for r in store.rows(self.MODULE)
                          if r.get("批次编号") == batch_no), None)
            if batch is None:
                return None
            linked = []
            for item in batch.get("items", []):
                lease = lease_svc.find_by_lease_no(item["租约编号"])
                completed = bool(lease and lease_svc.is_completed(lease))
                linked.append({
                    **item,
                    "租约状态": lease.get("status") if lease else "租约缺失",
                    "租约当前负责人": lease.get("负责人") if lease else "",
                    "在途锁定": lease.get("移交锁定") if lease else None,
                    # 已办结/已接班为终态，只有未转走租约可单独重提。
                    "可单独重提": item["受理结果"] not in TERMINAL_RESULTS and not completed,
                })
            return {
                "批次编号": batch["批次编号"],
                "原负责人": batch["原负责人"],
                "status": batch["status"],
                "提交次数": batch.get("提交次数", 1),
                "items": linked,
            }

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------
    def _find_item(self, lease_no: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        for batch in store.rows(self.MODULE):
            for item in batch.get("items", []):
                if item.get("租约编号") == lease_no:
                    return item, batch
        return None, None

    @staticmethod
    def _refresh_batch_status(batch: dict[str, Any]) -> None:
        items = batch.get("items", [])
        pending = any(i["受理结果"] == HANDOFF_DISPATCHED for i in items)
        batch["pending"] = pending
        batch["status"] = "待确认" if pending else "已确认"
        batch["abnormal"] = any(i.get("abnormal") for i in items)

    @staticmethod
    def _apply_lease_ops(lease_svc: LeaseService,
                         ops: list[Callable[[LeaseService], None]]) -> None:
        """在独立的 lease 写事务里执行租约变更，确保跨模块写入可持久化。"""
        if not ops:
            return
        with store.edit("lease"):
            for op in ops:
                op(lease_svc)

    def _write_back_drain(self, drain_id: Any, items: list[dict[str, Any]]) -> None:
        """把每份租约的受理结果回写优雅停服排空清单。"""
        if drain_id is None:
            return
        with store.edit("drain"):
            drain = store.find("drain", int(drain_id))
            if drain is None or not isinstance(drain.get("排空清单"), list):
                return
            by_lease = {i["租约编号"]: i for i in items}
            for row in drain["排空清单"]:
                item = by_lease.get(row.get("租约编号"))
                if item is None:
                    continue
                row["受理结果"] = item["受理结果"]
                row["实际接班人"] = item.get("实际接班人", "")
                row["原负责人"] = item.get("原负责人", row.get("原负责人", ""))
                row["拟接班人"] = item.get("拟接班人", row.get("拟接班人", ""))
                if item.get("接班凭据"):
                    row["接班凭据"] = item["接班凭据"]
