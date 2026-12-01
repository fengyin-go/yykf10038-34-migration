<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="String(row.id)" :data-testid="`row-${row.id}`" :data-status="String(row.status)">
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td>{{ row.status }}</td>
          <td class="row-actions">
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click="runAction(action, row)"
            >
              {{ action }}
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" required />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <section
      v-if="meta.key === 'patrol_route' || meta.key === 'illegal_clue'"
      class="cross-section receipt-panel"
      data-testid="receipt-panel"
    >
      <h3>{{ meta.key === 'patrol_route' ? '巡护交接记录' : '线索办理回执' }}</h3>
      <p class="page-desc">
        {{ meta.key === 'patrol_route'
          ? '迁移时随路线一并迁入；已接收的交接保持原接收时间，重复导入不降级。'
          : '审核移交回执按回执号去重；已受理证据不会被重复导入覆盖。' }}
      </p>
      <div v-if="receiptRows.length" class="receipt-list">
        <article
          v-for="item in receiptRows"
          :key="String(item.receipt_no)"
          class="receipt-item"
          :data-testid="`receipt-${item.receipt_no}`"
        >
          <header>
            <strong>{{ item.receipt_no }}</strong>
            <span class="tag">{{ item.handover_state ?? item.evidence_state }}</span>
          </header>
          <p>{{ item.note ?? item.evidence ?? '—' }}</p>
          <p v-if="meta.key === 'patrol_route'">
            路线：{{ item.route_code }}　{{ item.from_operator ?? '' }} → {{ item.to_operator ?? '' }}
            <span v-if="item.received_at">　接收于 {{ item.received_at }}</span>
          </p>
          <p v-else>
            线索：{{ item.clue_code }}　移交单位：{{ item.handed_to || '—' }}
            <span v-if="item.accepted_at">　受理于 {{ item.accepted_at }}</span>
          </p>
          <button
            v-if="meta.key === 'illegal_clue' && item.evidence_state === '已受理'"
            class="btn"
            type="button"
            :data-testid="`resume-${item.receipt_no}`"
            @click="resumeHandover(item)"
          >
            凭回执续办审核移交
          </button>
        </article>
      </div>
      <p v-else class="empty-state">当前没有{{ meta.key === 'patrol_route' ? '巡护交接' : '办理回执' }}记录</p>
    </section>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  createEntry,
  downloadEntries,
  listEntries,
  loadClueReceipts,
  loadRouteHandovers,
  moduleMeta,
  resumeClueHandover,
  runAction as applyAction,
} from '@/api/backend-service'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
const receiptRows = ref<Record<string, any>[]>([])
const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === meta.statuses[meta.statuses.length - 1]).length,
  },
])
const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)

function resetFilters() {
  filters.value = {}
  void reload()
}

async function exportRows() {
  errorMessage.value = ''
  try {
    await downloadEntries(meta.key, filters.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

function openCreate() {
  createValues.value = Object.fromEntries(meta.fields.map((field) => [field, '']))
  errorMessage.value = ''
  showCreate.value = true
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    const result = await createEntry(meta.key, createValues.value)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  try {
    const result = await applyAction(meta.key, Number(row.id), action)
    if (!result.ok) throw new Error(result.message)
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  }
}

async function reload() {
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    rows.value = payload.items
    total.value = payload.total
    await reloadReceipts(payload.items.map((row) => Number(row.id)))
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

async function reloadReceipts(ids: number[]) {
  if (meta.key === 'patrol_route') {
    const collected: Record<string, any>[] = []
    for (const id of ids) {
      const result = await loadRouteHandovers(id)
      collected.push(...(result.handovers ?? []))
    }
    receiptRows.value = collected
  } else if (meta.key === 'illegal_clue') {
    const collected: Record<string, any>[] = []
    for (const id of ids) {
      const result = await loadClueReceipts(id)
      collected.push(...(result.receipts ?? []))
    }
    receiptRows.value = collected
  }
}

async function resumeHandover(item: Record<string, any>) {
  errorMessage.value = ''
  try {
    const clue = rows.value.find((row) => String(row['线索编号']) === String(item.clue_code))
    if (!clue) throw new Error('列表中没有对应线索')
    const handedTo = window.prompt('移交单位', String(item.handed_to || 'XX森林公安分局'))
    if (!handedTo) return
    const result = await resumeClueHandover(Number(clue.id), String(item.receipt_no), handedTo)
    if (!result.ok) throw new Error(result.message)
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '续办失败'
  }
}

onMounted(reload)
</script>
