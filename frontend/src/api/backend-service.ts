import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }
export type { ActionResult, EntryRow }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters)
  query.set('size', '200')
  const items: EntryRow[] = []
  for (let page = 1; ; page++) {
    query.set('page', String(page))
    const response = await request(`/api/${key}?${query}`)
    if (!response.ok) throw new Error('业务数据读取失败')
    const result: PageResult = await response.json()
    items.push(...result.items)
    if (!result.items.length || items.length >= result.total) {
      return { ...result, items, total: items.length }
    }
  }
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  })
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}

// ---- 优雅停服批量移交 ----

export type HandoffLeaseItem = {
  租约编号: string
  拟接班人: string
}

export type HandoffResultItem = {
  租约编号: string
  租约id?: number | null
  原负责人: string
  拟接班人: string
  实际接班人: string
  受理结果: string
  说明: string
  接班凭据?: string
  迟到?: boolean
  abnormal?: boolean
  租约状态?: string
  租约当前负责人?: string
  可单独重提?: boolean
}

export type HandoffBatch = {
  id: number
  批次编号: string
  停服记录id?: number | null
  停服记录?: string
  原负责人: string
  status: string
  pending: boolean
  abnormal: boolean
  提交次数: number
  items?: HandoffResultItem[]
}

export type HandoffActionResult = ActionResult & {
  entry?: HandoffBatch | null
}

async function postHandoff(path: string, body: Record<string, unknown>): Promise<HandoffActionResult> {
  const response = await request(path, {
    method: 'POST',
    body: JSON.stringify(body),
  })
  return await response.json()
}

export async function submitHandoffBatch(
  批次编号: string,
  原负责人: string,
  停服记录id: number | null,
  移交项: HandoffLeaseItem[],
): Promise<HandoffActionResult> {
  return postHandoff('/api/handoff/batches', { 批次编号, 原负责人, 停服记录id, 移交项 })
}

export async function acceptTakeover(payload: {
  租约编号: string
  拟接班人: string
  接班凭据?: string
  迟到?: boolean
}): Promise<HandoffActionResult> {
  return postHandoff('/api/handoff/accept', payload)
}

export async function reportStaleCompletion(payload: {
  租约编号: string
  执行器: string
}): Promise<HandoffActionResult> {
  return postHandoff('/api/handoff/stale-completion', payload)
}

export async function retryHandoffLease(payload: {
  批次编号: string
  租约编号: string
  拟接班人?: string
}): Promise<HandoffActionResult> {
  return postHandoff('/api/handoff/retry', payload)
}

export async function reportCredential(payload: {
  租约编号: string
  接班执行器?: string
  接班凭据: string
}): Promise<HandoffActionResult> {
  return postHandoff('/api/handoff/credential', payload)
}

export async function reopenHandoffBatch(批次编号: string): Promise<HandoffActionResult> {
  const response = await request(`/api/handoff/batches/${encodeURIComponent(批次编号)}`)
  if (!response.ok) throw new Error('移交批次读取失败')
  return await response.json()
}

export async function listDrainRows(): Promise<EntryRow[]> {
  const result = await listEntries('drain')
  return result.items
}
