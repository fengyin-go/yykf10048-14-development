<template>
  <section class="page handoff-page">
    <header class="page-head">
      <div>
        <h2>优雅停服 · 批量移交</h2>
        <p class="page-desc">
          W8 排空后多选未完成租约一次提交批量移交表，租约分配逐条受理并回复各自接班结果；
          已办结不派发、已接班不重复移交，受理结果回写排空清单。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn ghost" type="button" @click="reloadAll">刷新数据</button>
      </div>
    </header>

    <p v-if="message" class="page-foot" :class="errorMessage ? 'error-text' : ''">
      {{ errorMessage || message }}
    </p>

    <!-- 1. 新建批量移交表 -->
    <article class="panel">
      <h3>新建批量移交表</h3>
      <form class="analysis-form" @submit.prevent="submitBatch">
        <label>
          批次编号
          <input v-model="form.batchNo" data-testid="handoff-batch-no" placeholder="如 HB-20261204-01" required />
        </label>
        <label>
          原负责人（排空执行器）
          <input v-model="form.owner" data-testid="handoff-owner" required />
        </label>
        <label>
          关联优雅停服记录
          <select v-model="form.drainId" data-testid="handoff-drain">
            <option :value="null">不关联</option>
            <option v-for="d in drains" :key="d.id" :value="Number(d.id)">
              #{{ d.id }} {{ d.负责人 }}（{{ d.未完成任务 }}）
            </option>
          </select>
        </label>
        <div class="lease-picker">
          <span class="picker-title">多选待移交租约（逐条列出原负责人与拟接班人）</span>
          <label v-for="lease in selectableLeases" :key="lease.id" class="lease-chip"
            :class="{ picked: isPicked(lease) }">
            <input type="checkbox" :value="leaseNo(lease)" v-model="form.picked"
              :data-testid="`pick-${leaseNo(lease)}`" />
            <span>{{ leaseNo(lease) }} · 原 {{ lease.负责人 }}</span>
            <input
              class="successor-input"
              :value="successorOf(leaseNo(lease))"
              :data-testid="`successor-${leaseNo(lease)}`"
              placeholder="拟接班人"
              @input="onSuccessorInput(leaseNo(lease), $event)"
            />
          </label>
        </div>
        <button class="btn primary" data-testid="handoff-submit" type="submit" :disabled="busy || !form.picked.length">
          {{ busy ? '提交中…' : `批量提交（${form.picked.length} 条）` }}
        </button>
      </form>
    </article>

    <!-- 2. 移交批次与逐项接班结果 -->
    <article class="panel">
      <h3>批量移交表与逐项接班结果</h3>
      <div v-if="!batches.length" class="empty-state">暂无移交批次，先在上方批量提交。</div>
      <div v-for="batch in batches" :key="batch.id" class="batch-block" :data-testid="`batch-${batch.批次编号}`">
        <div class="batch-head">
          <strong>{{ batch.批次编号 }}</strong>
          <span class="tag">原负责人：{{ batch.原负责人 }}</span>
          <span class="tag">{{ batch.status }}</span>
          <span class="tag">提交 {{ batch.提交次数 }} 次</span>
          <button class="link" type="button" :data-testid="`reopen-${batch.批次编号}`"
            @click="reopen(batch.批次编号)">重新打开核对</button>
        </div>
        <p v-if="!batch.items || !batch.items.length" class="empty-state">
          该批次为通用登记记录，暂无逐条移交项。
        </p>
        <div v-else class="table-scroll">
          <table class="data-table">
            <thead>
              <tr>
                <th>租约编号</th><th>原负责人</th><th>拟接班人</th>
                <th>受理结果</th><th>实际接班人</th><th>接班凭据</th><th>说明</th><th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in batch.items" :key="item.租约编号"
                :data-testid="`item-${batch.批次编号}-${item.租约编号}`"
                :class="{ 'abnormal-row': item.abnormal }">
                <td>{{ item.租约编号 }}</td>
                <td>{{ item.原负责人 }}</td>
                <td>{{ item.拟接班人 }}</td>
                <td>
                  <span class="result-tag" :data-result="item.受理结果">{{ item.受理结果 }}</span>
                  <em v-if="item.迟到" class="late-flag">答复迟到</em>
                </td>
                <td>{{ item.实际接班人 || '—' }}</td>
                <td>{{ item.接班凭据 || '—' }}</td>
                <td class="note-cell">{{ item.说明 }}</td>
                <td class="row-actions">
                  <button class="link" type="button"
                    v-if="item.受理结果 === '已派单待接班'"
                    :data-testid="`accept-${item.租约编号}`"
                    @click="accept(item, false)">接班确认</button>
                  <button class="link" type="button"
                    v-if="item.受理结果 === '已派单待接班'"
                    :data-testid="`accept-late-${item.租约编号}`"
                    @click="accept(item, true)">迟到接班确认</button>
                  <button class="link" type="button"
                    :data-testid="`stale-${item.租约编号}`"
                    @click="stale(item)">旧执行器完成回执</button>
                  <button class="link" type="button"
                    v-if="canRetry(item)"
                    :data-testid="`retry-${item.租约编号}`"
                    @click="retry(batch, item)">单独重提</button>
                  <button class="link" type="button"
                    v-if="item.受理结果 === '接班已确认' && !item.接班凭据"
                    :data-testid="`cred-${item.租约编号}`"
                    @click="credential(item)">补报接收凭据</button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </article>

    <!-- 3. 排空清单：逐项核对实际接班人 -->
    <article class="panel">
      <h3>优雅停服排空清单（受理结果回写）</h3>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr><th>停服记录</th><th>租约编号</th><th>原负责人</th><th>拟接班人</th><th>受理结果</th><th>实际接班人</th><th>接收凭据</th></tr>
          </thead>
          <tbody>
            <template v-for="d in drains" :key="d.id">
              <tr v-for="row in drainChecklist(d)" :key="`${d.id}-${row.租约编号}`">
                <td>#{{ d.id }} {{ d.负责人 }}</td>
                <td>{{ row.租约编号 }}</td>
                <td>{{ row.原负责人 }}</td>
                <td>{{ row.拟接班人 }}</td>
                <td><span class="result-tag" :data-result="row.受理结果">{{ row.受理结果 }}</span></td>
                <td>{{ row.实际接班人 || '—' }}</td>
                <td>{{ row.接班凭据 || '—' }}</td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>
    </article>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import {
  acceptTakeover,
  listEntries,
  reopenHandoffBatch,
  reportCredential,
  reportStaleCompletion,
  retryHandoffLease,
  submitHandoffBatch,
} from '@/api/backend-service'
import type {
  ActionResult,
  EntryRow,
  HandoffActionResult,
  HandoffBatch,
  HandoffResultItem,
} from '@/api/backend-service'

type ChecklistRow = {
  租约编号: string
  原负责人: string
  拟接班人: string
  受理结果: string
  实际接班人: string
  接班凭据?: string
}

const leases = ref<EntryRow[]>([])
const batches = ref<HandoffBatch[]>([])
const drains = ref<EntryRow[]>([])
const busy = ref(false)
const message = ref('')
const errorMessage = ref('')
const successorMap = reactive<Record<string, string>>({})

const form = reactive({
  batchNo: '',
  owner: 'W8',
  drainId: 4 as number | null,
  picked: [] as string[],
})

const selectableLeases = computed(() =>
  leases.value.filter((lease) => String(lease.负责人) === form.owner),
)

function leaseNo(lease: EntryRow): string {
  return String(lease.租约编号)
}

function isPicked(lease: EntryRow): boolean {
  return form.picked.includes(leaseNo(lease))
}

function successorOf(leaseNoValue: string): string {
  return successorMap[leaseNoValue] ?? 'W9'
}

function setSuccessor(leaseNoValue: string, value: string) {
  successorMap[leaseNoValue] = value
}

function onSuccessorInput(leaseNoValue: string, event: Event) {
  setSuccessor(leaseNoValue, (event.target as HTMLInputElement).value)
}

function canRetry(item: HandoffResultItem): boolean {
  if (item.可单独重提 === false) return false
  return item.受理结果 !== '接班已确认' && item.受理结果 !== '原租约已办结'
}

function drainChecklist(drain: EntryRow): ChecklistRow[] {
  const list = drain['排空清单']
  return Array.isArray(list) ? (list as ChecklistRow[]) : []
}

function notify(result: ActionResult) {
  errorMessage.value = result.ok ? '' : result.message
  message.value = result.message
}

async function reloadAll() {
  message.value = ''
  errorMessage.value = ''
  try {
    const [leasePage, handoffPage, drainPage] = await Promise.all([
      listEntries('lease'),
      listEntries('handoff'),
      listEntries('drain'),
    ])
    leases.value = leasePage.items
    batches.value = handoffPage.items as unknown as HandoffBatch[]
    drains.value = drainPage.items
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '数据读取失败'
  }
}

async function submitBatch() {
  busy.value = true
  try {
    const items = form.picked.map((leaseNo) => ({
      租约编号: leaseNo,
      拟接班人: successorOf(leaseNo) || 'W9',
    }))
    const result = await submitHandoffBatch(form.batchNo, form.owner, form.drainId, items)
    notify(result)
    if (result.ok) {
      form.batchNo = ''
      form.picked = []
    }
    await reloadAll()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '批量提交失败'
  } finally {
    busy.value = false
  }
}

async function accept(item: HandoffResultItem, late: boolean) {
  const result = await acceptTakeover({
    租约编号: item.租约编号,
    拟接班人: item.拟接班人,
    接班凭据: `ACK-${item.租约编号}`,
    迟到: late,
  })
  notify(result)
  await reloadAll()
}

async function stale(item: HandoffResultItem) {
  const result = await reportStaleCompletion({
    租约编号: item.租约编号,
    执行器: item.原负责人,
  })
  notify(result)
  await reloadAll()
}

async function retry(batch: HandoffBatch, item: HandoffResultItem) {
  const result = await retryHandoffLease({
    批次编号: batch.批次编号,
    租约编号: item.租约编号,
    拟接班人: item.拟接班人,
  })
  notify(result)
  await reloadAll()
}

async function credential(item: HandoffResultItem) {
  const result = await reportCredential({
    租约编号: item.租约编号,
    接班执行器: item.实际接班人 || item.拟接班人,
    接班凭据: `RCPT-${item.租约编号}-${Date.now()}`,
  })
  notify(result)
  await reloadAll()
}

async function reopen(batchNo: string) {
  const result = await reopenHandoffBatch(batchNo)
  notify(result)
  await reloadAll()
  if (result.ok && result.entry) {
    message.value = `批次 ${batchNo} 已重新打开，可逐条查看与原租约关联的接班结果`
  }
}

onMounted(reloadAll)
</script>

<style scoped>
.handoff-page {
  display: flex;
  flex-direction: column;
  gap: 18px;
}
.panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 16px 18px;
}
.panel h3 {
  margin: 0 0 12px;
  font-size: 16px;
}
.lease-picker {
  flex-basis: 100%;
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
}
.picker-title {
  flex-basis: 100%;
  font-size: 12px;
  color: var(--muted);
}
.lease-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 6px 10px;
  font-size: 13px;
  background: #f8faf8;
}
.lease-chip.picked {
  border-color: var(--brand);
  background: #eef5ef;
}
.successor-input {
  width: 90px;
  padding: 4px 6px;
  border: 1px solid #9eafa4;
  border-radius: 6px;
}
.batch-block {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px;
  margin-bottom: 14px;
}
.batch-head {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  margin-bottom: 10px;
}
.tag {
  font-size: 12px;
  background: #e6ede7;
  border-radius: 999px;
  padding: 2px 10px;
  color: #344e40;
}
.result-tag {
  font-size: 12px;
  padding: 2px 8px;
  border-radius: 999px;
  background: #eef2f0;
  white-space: nowrap;
}
.result-tag[data-result='接班已确认'] {
  background: #d9f0e1;
  color: #1d6f42;
}
.result-tag[data-result='原租约已办结'] {
  background: #e7ebef;
  color: #475569;
}
.result-tag[data-result='重复移交拦截'],
.abnormal-row .result-tag {
  background: #fbe3e0;
  color: #b42318;
}
.abnormal-row {
  background: #fff7f6;
}
.late-flag {
  display: block;
  font-size: 11px;
  color: #b45309;
  font-style: normal;
  margin-top: 2px;
}
.note-cell {
  max-width: 280px;
  color: var(--muted);
  font-size: 12px;
}
</style>
