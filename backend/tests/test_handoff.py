# 优雅停服批量移交剧情测试
#
# 剧情：W8 排空后多选 L1、L2、L3 一次提交批量移交表，租约分配逐条受理；
# L1 已办结不再派发；W9 接走 L2 后断线，旧执行器迟到完成回执与整批重送
# 都不能让 L2 再次派出；L3 未转走可单独办理；重复提交只认原移交结果。
import os
import uuid

os.environ.setdefault("WORKBENCH_DB", "/tmp/wb-handoff-test.sqlite3")

from app.services import SERVICES  # noqa: E402
from app.services.handoff import (  # noqa: E402
    RETRIABLE_RESULTS,
    TERMINAL_RESULTS,
)
from app.services.lease import (  # noqa: E402
    HANDOFF_ACCEPTED,
    HANDOFF_BLOCKED,
    HANDOFF_COMPLETED_FIRST,
    HANDOFF_DISPATCHED,
    HANDOFF_STALE_RECEIPT,
    LeaseService,
)
from app.store import store  # noqa: E402

DRAIN_ID = 4
handoff = SERVICES["handoff"]
lease_svc = LeaseService()


def _lease(no):
    return lease_svc.find_by_lease_no(no)


def _items(batch):
    return {item["租约编号"]: item for item in batch["items"]}


def _drain_rows():
    return {row["租约编号"]: row for row in store.find("drain", DRAIN_ID)["排空清单"]}


def _batch_no(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _reset_story_leases():
    """把 L1/L2/L3 与移交表恢复到剧情初始态，保证各用例相互隔离。"""
    with store.edit("lease"):
        for no in ("L1", "L2", "L3"):
            lease = lease_svc.find_by_lease_no(no)
            lease["status"] = "待确认"
            lease["pending"] = True
            lease["abnormal"] = False
            lease["负责人"] = "W8"
            lease.pop("实际接班人", None)
            lease.pop("接班凭据", None)
            lease.pop("已完成", None)
            lease["移交锁定"] = None
    with store.edit("handoff"):
        store.rows("handoff").clear()
    with store.edit("drain"):
        drain = store.find("drain", DRAIN_ID)
        for row in drain["排空清单"]:
            row["受理结果"] = "待移交"
            row["实际接班人"] = ""
            row.pop("接班凭据", None)


def _mark_completed(no):
    """在 lease 写事务里把租约办结（模拟原执行器完成回执先到）。"""
    with store.edit("lease"):
        lease_svc.mark_completed(lease_svc.find_by_lease_no(no))


def _submit(batch_no, owner="W8", drain_id=DRAIN_ID,
            leases=("L1", "L2", "L3"), successor="W9"):
    return handoff.submit_batch({
        "批次编号": batch_no,
        "原负责人": owner,
        "停服记录id": drain_id,
        "移交项": [{"租约编号": no, "拟接班人": successor} for no in leases],
    })


class TestBatchHandoffStory:
    def test_full_story(self):
        _reset_story_leases()
        # 0) 种子就绪：L1/L2/L3 均为 W8 待确认租约
        for no in ("L1", "L2", "L3"):
            lease = _lease(no)
            assert lease is not None and lease["负责人"] == "W8"
            assert not lease_svc.is_completed(lease)

        # 1) L1 先办结：原执行器 W8 的完成回执先于接班确认到达
        _mark_completed("L1")
        assert lease_svc.is_completed(_lease("L1"))

        # 2) 批量提交 L1/L2/L3，逐条列出 W8 与拟接班人 W9
        batch_no = _batch_no("B")
        batch, msg = _submit(batch_no)
        assert batch is not None, msg
        assert batch["原负责人"] == "W8"
        items = _items(batch)
        for no in ("L1", "L2", "L3"):
            # 每项都带原负责人和拟接班人
            assert items[no]["原负责人"] == "W8"
            assert items[no]["拟接班人"] == "W9"
        # L1 已办结：不向新执行器派发；L2/L3 正常派单
        assert items["L1"]["受理结果"] == HANDOFF_COMPLETED_FIRST
        assert "未派发" in items["L1"]["实际接班人"]
        assert not _lease("L1").get("移交锁定")
        for no in ("L2", "L3"):
            assert items[no]["受理结果"] == HANDOFF_DISPATCHED
            assert _lease(no)["移交锁定"]["批次编号"] == batch_no
        # 受理结果已回写排空清单
        assert _drain_rows()["L1"]["受理结果"] == HANDOFF_COMPLETED_FIRST
        assert _drain_rows()["L2"]["受理结果"] == HANDOFF_DISPATCHED
        assert _drain_rows()["L3"]["受理结果"] == HANDOFF_DISPATCHED

        # 3) W9 实际接走 L2（接班确认），随后断线
        accepted, msg = handoff.accept_takeover(
            {"租约编号": "L2", "拟接班人": "W9", "接班凭据": "ACK-L2-001"})
        assert accepted is not None, msg
        l2 = _items(accepted)["L2"]
        assert l2["受理结果"] == HANDOFF_ACCEPTED
        # 移交结果逐项给出原负责人与实际接班人
        assert l2["原负责人"] == "W8"
        assert l2["实际接班人"] == "W9"
        assert _lease("L2")["负责人"] == "W9"
        assert _lease("L2")["实际接班人"] == "W9"
        assert _drain_rows()["L2"]["实际接班人"] == "W9"

        # 4) 旧执行器迟到完成回执：L2 已被 W9 接走，回执忽略且不再次派出
        stale, msg = handoff.stale_completion(
            {"租约编号": "L2", "执行器": "W8"})
        assert stale is not None, msg
        l2_stale = _items(stale)["L2"]
        assert l2_stale["受理结果"] == HANDOFF_ACCEPTED  # 原接班结果不被覆盖
        assert l2_stale["abnormal"] is True
        assert "忽略" in l2_stale["说明"]
        assert _lease("L2")["负责人"] == "W9"  # 接班人不变
        assert _drain_rows()["L2"]["实际接班人"] == "W9"

        # 5) 重送整批：同批次重送幂等，L2 不再次派出、L3 维持可办理的在途结果
        again, msg = _submit(batch_no)
        assert again["批次编号"] == batch_no
        assert "重复提交" in msg
        assert again["提交次数"] == 2
        # 每份租约只认原来的移交结果
        assert _items(again)["L1"]["受理结果"] == HANDOFF_COMPLETED_FIRST
        assert _items(again)["L2"]["受理结果"] == HANDOFF_ACCEPTED
        assert _items(again)["L3"]["受理结果"] == HANDOFF_DISPATCHED

        # 6) 另开全新批次重投：L2 已接班、L3 在途，均不得再次派出（重复移交拦截）
        other_no = _batch_no("B")
        other, _ = _submit(other_no, leases=("L2", "L3"))
        other_items = _items(other)
        assert other_items["L2"]["受理结果"] == HANDOFF_BLOCKED
        assert other_items["L3"]["受理结果"] == HANDOFF_BLOCKED
        # 在途的 L3 负责人仍为 W8，未被新批次改写
        assert _lease("L3")["负责人"] == "W8"

        # 7) L2 的接替确认答复迟到（重复/迟到确认沿用原结果，不重复派单）
        late, msg = handoff.accept_takeover(
            {"租约编号": "L2", "拟接班人": "W9", "迟到": True})
        assert late is not None, msg
        assert _items(late)["L2"]["受理结果"] == HANDOFF_ACCEPTED
        assert _lease("L2")["负责人"] == "W9"

        # 8) W9 补报原接收凭据：停服清单可逐项核对实际接班人
        cred, msg = handoff.report_credential(
            {"租约编号": "L2", "接班执行器": "W9", "接班凭据": "RECEIPT-L2-FINAL"})
        assert cred is not None, msg
        assert _items(cred)["L2"]["接班凭据"] == "RECEIPT-L2-FINAL"
        assert _drain_rows()["L2"]["接班凭据"] == "RECEIPT-L2-FINAL"
        assert _drain_rows()["L2"]["实际接班人"] == "W9"

        # 9) 重新打开同一批：逐条查看与原租约关联的接替结果
        reopened = handoff.reopen_batch(batch_no)
        assert reopened is not None
        rel1 = next(i for i in reopened["items"] if i["租约编号"] == "L1")
        assert rel1["可单独重提"] is False
        rel2 = next(i for i in reopened["items"] if i["租约编号"] == "L2")
        assert rel2["实际接班人"] == "W9"
        assert rel2["租约当前负责人"] == "W9"
        rel3 = next(i for i in reopened["items"] if i["租约编号"] == "L3")
        assert rel3["可单独重提"] is True

        # 10) 未接收的 L3 单独办理（重提后 W9 接班）
        retried, msg = handoff.retry_single(
            {"批次编号": batch_no, "租约编号": "L3", "拟接班人": "W9"})
        assert retried is not None, msg
        assert _items(retried)["L3"]["受理结果"] == HANDOFF_DISPATCHED
        accepted3, msg = handoff.accept_takeover(
            {"租约编号": "L3", "拟接班人": "W9"})
        assert _items(accepted3)["L3"]["受理结果"] == HANDOFF_ACCEPTED
        assert _lease("L3")["负责人"] == "W9"
        assert _drain_rows()["L3"]["实际接班人"] == "W9"


class TestHandoffRules:
    def test_completed_lease_never_dispatched(self):
        _reset_story_leases()
        _mark_completed("L1")
        batch, _ = _submit(_batch_no("R"), leases=("L1",))
        item = _items(batch)["L1"]
        assert item["受理结果"] == HANDOFF_COMPLETED_FIRST
        assert item["实际接班人"].startswith("—")

    def test_duplicate_batch_is_idempotent(self):
        _reset_story_leases()
        batch_no = _batch_no("R")
        first, _ = _submit(batch_no, leases=("L3",))
        first_result = _items(first)["L3"]["受理结果"]
        second, msg = _submit(batch_no, leases=("L3",))
        assert "重复提交" in msg
        assert second["id"] == first["id"]
        assert _items(second)["L3"]["受理结果"] == first_result
        assert second["提交次数"] == 2

    def test_handed_off_lease_cannot_retry_or_redispatch(self):
        _reset_story_leases()
        batch_no = _batch_no("R")
        _submit(batch_no, leases=("L2",))
        handoff.accept_takeover({"租约编号": "L2", "拟接班人": "W9"})
        # 已接班的 L2 单独重提必须被拒
        result, msg = handoff.retry_single(
            {"批次编号": batch_no, "租约编号": "L2"})
        assert result is None
        assert "不能重复移交" in msg
        # 全新批次再次移交 L2 也被拦截，不会派单
        other, _ = _submit(_batch_no("R"), leases=("L2",))
        assert _items(other)["L2"]["受理结果"] == HANDOFF_BLOCKED
        assert _lease("L2")["负责人"] == "W9"

    def test_result_sets_consistency(self):
        assert HANDOFF_ACCEPTED in TERMINAL_RESULTS
        assert HANDOFF_COMPLETED_FIRST in TERMINAL_RESULTS
        assert HANDOFF_DISPATCHED in RETRIABLE_RESULTS
        assert HANDOFF_STALE_RECEIPT in RETRIABLE_RESULTS
        assert HANDOFF_BLOCKED in RETRIABLE_RESULTS

    def test_wrong_successor_rejected(self):
        _reset_story_leases()
        batch_no = _batch_no("R")
        handoff.submit_batch({
            "批次编号": batch_no, "原负责人": "W8", "停服记录id": DRAIN_ID,
            "移交项": [{"租约编号": "L3", "拟接班人": "W9"}],
        })
        result, msg = handoff.accept_takeover(
            {"租约编号": "L3", "拟接班人": "WX"})
        assert result is None
        assert "不符" in msg

    def test_every_item_names_owner_and_successor(self):
        _reset_story_leases()
        batch, _ = _submit(_batch_no("R"), leases=("L3",))
        for item in batch["items"]:
            assert item["原负责人"] == "W8"
            assert item["拟接班人"] == "W9"
            assert "实际接班人" in item
            assert item["受理结果"]

    def test_drain_writeback_per_lease(self):
        _reset_story_leases()
        _submit(_batch_no("R"), leases=("L3",))
        row = _drain_rows()["L3"]
        assert row["原负责人"] == "W8"
        assert row["拟接班人"] == "W9"
        assert row["受理结果"] == HANDOFF_DISPATCHED

    def test_inflight_lease_blocked_in_other_batch(self):
        _reset_story_leases()
        _submit(_batch_no("R"), leases=("L3",))
        other, _ = _submit(_batch_no("R"), leases=("L3",))
        assert _items(other)["L3"]["受理结果"] == HANDOFF_BLOCKED


if __name__ == "__main__":
    import pytest

    pytest.main([__file__, "-v"])
