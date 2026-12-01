import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}?${query}`)
  if (!response.ok) throw new Error('业务数据读取失败')
  return await response.json()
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

// --- 跨模块联动 API ---

export async function loadCrossDashboard(): Promise<any> {
  const response = await request('/api/cross/dashboard')
  if (!response.ok) throw new Error('跨模块看板读取失败')
  return await response.json()
}

export async function loadRouteObservations(routeId: number): Promise<any> {
  const response = await request(`/api/cross/route/${routeId}/observations`)
  if (!response.ok) throw new Error('路线关联观测加载失败')
  return await response.json()
}

export async function loadRouteIllegalClues(routeId: number): Promise<any> {
  const response = await request(`/api/cross/route/${routeId}/illegal-clues`)
  if (!response.ok) throw new Error('路线关联线索加载失败')
  return await response.json()
}

export async function loadReportSummary(reportId: number): Promise<any> {
  const response = await request(`/api/cross/report/${reportId}/summary`)
  if (!response.ok) throw new Error('报告汇总加载失败')
  return await response.json()
}

// --- 迁移联 / 巡护交接 / 线索回执 ---

export async function loadMigrationStatus(): Promise<any> {
  const response = await request('/api/migration/status')
  if (!response.ok) throw new Error('迁移状态读取失败')
  return await response.json()
}

export async function loadMigrationLink(linkNo: string): Promise<any> {
  const response = await request(`/api/migration/links/${encodeURIComponent(linkNo)}`)
  if (!response.ok) throw new Error('迁移联读取失败')
  return await response.json()
}

export async function loadRouteHandovers(routeId: number): Promise<any> {
  const response = await request(`/api/patrol_route/${routeId}/handovers`)
  if (!response.ok) throw new Error('巡护交接读取失败')
  return await response.json()
}

export async function loadClueReceipts(clueId: number): Promise<any> {
  const response = await request(`/api/illegal_clue/${clueId}/receipts`)
  if (!response.ok) throw new Error('线索回执读取失败')
  return await response.json()
}

export async function resumeClueHandover(
  clueId: number,
  receiptNo: string,
  handedTo: string,
): Promise<ActionResult> {
  const response = await request(`/api/illegal_clue/${clueId}/handover`, {
    method: 'POST',
    body: JSON.stringify({ receipt_no: receiptNo, handed_to: handedTo }),
  })
  return await response.json()
}
