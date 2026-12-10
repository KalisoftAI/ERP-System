// Box-wise Production Records (weighing machine workflow) — Production page tabs.
// Covers: Production Records, Production Summary, Tare Weight Settings and
// Machine Integration. The TCP receiver is opt-in and monitored here; SIMULATION
// mode demonstrates the receiving workflow without claiming a real machine.
import { useCallback, useEffect, useState } from 'react'
import {
  Plus, Pencil, RefreshCw, Trash2, Download, Search, Scale, PlugZap,
  FlaskConical, RotateCcw, AlertTriangle, CheckCircle2, Info, Settings,
  Play, Square, Radio,
} from 'lucide-react'
import api, { downloadFile } from '../lib/api'
import { friendlyFailure } from '../lib/weighingFailure'
import {
  approvalBody, approvableIds, failureRows, isApprovable,
  previewSummary, resultSummary,
} from '../lib/recalculationPreview'
import { Card, Modal, Loading, Empty, Badge, StatCard, SearchSelect } from './ui'
import Table from './Table'
import { fmtNum, fmtWeighDate, fmtWeighTime } from '../lib/format'
import { useAuth } from '../context/AuthContext'

const today = () => new Date().toISOString().slice(0, 10)
const fmtWt = (v) => (v == null ? '—' : `${fmtNum(v)} kg`)
// Backend already derives these in IST; helpers are a safe fallback for older rows.
const weighDate = (r) => r.weighing_date || fmtWeighDate(r.weighed_at)
const weighTime = (r) => r.weighing_time || fmtWeighTime(r.weighed_at)

const SYNC_CLASS = {
  SYNCED: 'bg-green-100 text-green-700',
  PENDING: 'bg-amber-100 text-amber-700',
  FAILED: 'bg-red-100 text-red-600',
}
const TXN_CLASS = {
  PROCESSED: 'bg-green-100 text-green-700',
  RECEIVED: 'bg-blue-100 text-blue-700',
  DUPLICATE: 'bg-amber-100 text-amber-700',
  FAILED: 'bg-red-100 text-red-600',
}
const CONN_CLASS = {
  AWAITING_CONFIGURATION: 'bg-amber-100 text-amber-700',
  CONNECTED: 'bg-green-100 text-green-700',
  DISCONNECTED: 'bg-red-100 text-red-600',
}
const CONN_LABEL = {
  AWAITING_CONFIGURATION: 'Awaiting Configuration',
  CONNECTED: 'Connected',
  DISCONNECTED: 'Disconnected',
}
const RECEIVER_CLASS = {
  running: 'bg-green-100 text-green-700',
  stopped: 'bg-slate-100 text-slate-600',
}

// Friendly labels for the new classification enums. Unknown values are shown
// verbatim so the UI never invents a status the API did not return.
const LABELS = {
  HAND: 'Hand', MACHINE: 'Machine', UNKNOWN: 'Unknown',
  REGULAR: 'Regular', PRINTING: 'Printing', MAXION: 'Maxion', SP: 'SP',
  READY: 'Ready', TARE_MISSING: 'Tare Missing',
  SYNCED: 'Synced', PENDING: 'Pending', FAILED: 'Failed',
}
const shown = (v) => v !== null && v !== undefined
const labelOf = (v) => {
  if (!shown(v) || v === '') return '—'
  const s = String(v)
  return LABELS[s.toUpperCase()] || s
}
const fmtKg = (v) => (shown(v) ? fmtNum(v) : '—')
const CATEGORY_OPTIONS = ['REGULAR', 'PRINTING', 'MAXION', 'SP']
const GRADE_TYPE_OPTIONS = ['HAND', 'MACHINE', 'UNKNOWN']
const MANUAL_GRADE_TYPES = ['HAND', 'MACHINE']
const VARIANT_OPTIONS = ['S', 'M', 'L', 'XL']
const RECORD_STATUS_OPTIONS = ['READY', 'TARE_MISSING']
const FILTER_KEYS = ['search', 'product_id', 'size', 'grade', 'date_from', 'date_to',
  'sync_status', 'record_status', 'category', 'grade_type', 'variant']

// Summary breakdowns may arrive as a dict (new API) or a plain count (older
// rows); read whichever numeric field is present without assuming a shape.
const pickNum = (obj, keys) => {
  if (!shown(obj) || typeof obj !== 'object') return undefined
  for (const k of keys) {
    const v = obj[k]
    if (shown(v) && v !== '') return v
  }
  return undefined
}
const breakdown = (v) => {
  if (!shown(v)) return null
  if (typeof v === 'number') return { boxes: v, gross: undefined, tare: undefined, net: undefined }
  return {
    boxes: pickNum(v, ['total_boxes', 'boxes', 'count']),
    gross: pickNum(v, ['total_gross_weight', 'gross_weight', 'gross']),
    tare: pickNum(v, ['total_tare_weight', 'tare_weight', 'tare']),
    net: pickNum(v, ['total_net_weight', 'net_weight', 'net']),
  }
}
const breakdownBoxes = (v) => breakdown(v)?.boxes ?? 0

// Grouped-summary rows may label their bucket with any of these keys.
const GROUP_LABEL_KEYS = ['label', 'group_label', 'group', 'group_value', 'name', 'key', 'value',
  'grade_type', 'category', 'variant', 'film_size', 'production_date', 'date', 'size']
const groupLabel = (r) => {
  for (const k of GROUP_LABEL_KEYS) if (shown(r[k]) && r[k] !== '') return String(r[k])
  return '—'
}
const groupNum = (r, ...keys) => {
  for (const k of keys) if (shown(r[k])) return r[k]
  return 0
}
const groupedColumns = (title) => [
  { key: '_label', label: title, render: (r) => <span className="font-medium">{labelOf(groupLabel(r))}</span> },
  { key: '_boxes', label: 'Boxes', render: (r) => <span className="font-semibold tabular-nums">{fmtNum(groupNum(r, 'total_boxes', 'boxes', 'count'))}</span> },
  { key: '_gross', label: 'Gross', render: (r) => <span className="tabular-nums">{fmtWt(groupNum(r, 'total_gross_weight', 'gross_weight', 'gross'))}</span> },
  { key: '_tare', label: 'Tare', render: (r) => <span className="tabular-nums">{fmtWt(groupNum(r, 'total_tare_weight', 'tare_weight', 'tare'))}</span> },
  { key: '_net', label: 'Net', render: (r) => <span className="font-semibold text-green-700 tabular-nums">{fmtWt(groupNum(r, 'total_net_weight', 'net_weight', 'net'))}</span> },
]

function ReadinessCard({ label, value, tone }) {
  const b = breakdown(value)
  return (
    <div className={`rounded-xl border px-4 py-3 ${tone}`}>
      <div className="text-[0.6875rem] font-semibold uppercase tracking-wide">{label}</div>
      <div className="text-xl font-bold tabular-nums mt-0.5">{shown(b?.boxes) ? fmtNum(b.boxes) : '—'} <span className="text-xs font-medium">boxes</span></div>
      <div className="text-[0.6875rem] mt-1 tabular-nums opacity-80 flex flex-wrap gap-x-3">
        {shown(b?.gross) && <span>Gross {fmtWt(b.gross)}</span>}
        {shown(b?.tare) && <span>Tare {fmtWt(b.tare)}</span>}
        {shown(b?.net) && <span>Net {fmtWt(b.net)}</span>}
      </div>
    </div>
  )
}

function DetailField({ label, value, children, span = false }) {
  return (
    <div className={span ? 'col-span-2 sm:col-span-3' : ''}>
      <div className="text-[0.6875rem] font-semibold uppercase tracking-wide text-slate-400">{label}</div>
      <div className="text-sm text-slate-800 mt-0.5 break-words">{children ?? (!shown(value) || value === '' ? '—' : value)}</div>
    </div>
  )
}

// Shared, unit-tested classifier (frontend/src/lib/weighingFailure.js).

export function SyncBadge({ status }) {
  return <Badge className={SYNC_CLASS[status] || 'bg-slate-100 text-slate-600'} dot>{status || '—'}</Badge>
}

export function RecordStatusBadge({ status }) {
  if (status === 'READY') return <Badge className="bg-green-100 text-green-700" dot>Ready</Badge>
  return <Badge className="bg-amber-100 text-amber-700" dot>Tare Missing</Badge>
}

const EMPTY_FILTERS = {
  search: '', product_id: '', size: '', grade: '', date_from: '', date_to: '',
  sync_status: '', record_status: '', category: '', grade_type: '', variant: '',
}
const filterParams = (f) => ({
  search: f.search || undefined,
  product_id: f.product_id || undefined,
  size: f.size || undefined,
  grade: f.grade || undefined,
  date_from: f.date_from || undefined,
  date_to: f.date_to || undefined,
  sync_status: f.sync_status || undefined,
  record_status: f.record_status || undefined,
  category: f.category || undefined,
  grade_type: f.grade_type || undefined,
  variant: f.variant || undefined,
})

// ---------------------------------------------------------------------------
// 1. Production Records (box-wise)
// ---------------------------------------------------------------------------
export function ProductionRecordsTab({ products }) {
  const { user } = useAuth()
  const canManage = ['admin', 'manager'].includes(user?.role)
  const canWrite = user?.role && user.role !== 'viewer'

  const [items, setItems] = useState([])
  const [total, setTotal] = useState(0)
  const [summary, setSummary] = useState(null)
  const [sizes, setSizes] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [filters, setFilters] = useState(EMPTY_FILTERS)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(50)

  const [showForm, setShowForm] = useState(false)
  const [form, setForm] = useState({})
  const [formError, setFormError] = useState('')
  const [saving, setSaving] = useState(false)
  const [recalcBusy, setRecalcBusy] = useState(false)
  const [recalcResult, setRecalcResult] = useState(null)

  const [showDetails, setShowDetails] = useState(false)
  const [detailRecord, setDetailRecord] = useState(null)

  const [showEdit, setShowEdit] = useState(false)
  const [editForm, setEditForm] = useState({})
  const [editError, setEditError] = useState('')
  const [editSaving, setEditSaving] = useState(false)

  const [showManual, setShowManual] = useState(false)
  const [manualForm, setManualForm] = useState({})
  const [manualError, setManualError] = useState('')
  const [manualSaving, setManualSaving] = useState(false)

  const load = () => {
    setLoading(true)
    setError('')
    const q = filterParams(filters)
    const params = { ...q, page, page_size: pageSize }
    return Promise.all([
      api.get('/production/records', { params }),
      api.get('/production/records/summary', { params: q }),
    ])
      .then(([r, s]) => { setItems(r.data.items || []); setTotal(r.data.total || 0); setSummary(s.data) })
      .catch((e) => { setError(e.response?.data?.detail || e.message); setItems([]) })
      .finally(() => setLoading(false))
  }
  const loadSizes = () => api.get('/production/records/sizes')
    .then((r) => setSizes(r.data.items || [])).catch(() => {})

  useEffect(() => { loadSizes() }, [])
  useEffect(() => { load() }, [filters, page, pageSize])
  // An approved Tare Missing recalculation (Tare Settings tab) refreshes the
  // records list without a full page reload, using the existing event pattern.
  useEffect(() => {
    const refresh = () => load()
    window.addEventListener('kalika:production-records-refresh', refresh)
    return () => window.removeEventListener('kalika:production-records-refresh', refresh)
  }, [filters, page, pageSize])

  const openNew = () => {
    setForm({ production_date: today(), gross_weight: '', box_number: '', barcode: '', size: '', core_size_mm: '', grade: '', micron: '', remark: '', product_id: null, product: '' })
    setFormError('')
    setShowForm(true)
  }

  const saveRecord = async () => {
    setFormError('')
    if (!form.size?.trim()) { setFormError('Size is required (used to find the Tare Weight).'); return }
    if (!String(form.box_number || '').trim()) { setFormError('Box Number is required.'); return }
    const gross = Number(form.gross_weight)
    if (!gross || gross <= 0) { setFormError('Gross Weight must be greater than 0.'); return }
    const rawCore = form.core_size_mm
    const core = rawCore === '' || rawCore === null || rawCore === undefined ? null : Number(rawCore)
    if (core !== null && (!Number.isInteger(core) || core <= 0)) { setFormError('Core Size must be a positive whole number in mm.'); return }
    setSaving(true)
    try {
      await api.post('/production/records', {
        product_id: form.product_id || null,
        product: form.product || '',
        item_code: form.item_code || '',
        size: form.size.trim(),
        core_size_mm: core,
        grade: form.grade || '',
        micron: form.micron || '',
        production_date: form.production_date || today(),
        box_number: String(form.box_number).trim(),
        barcode: form.barcode?.trim() || null,
        gross_weight: gross,
        remark: form.remark || '',
      })
      setShowForm(false)
      setForm({})
      load(); loadSizes()
    } catch (e) {
      setFormError(e.response?.data?.detail || e.message)
    } finally {
      setSaving(false)
    }
  }

  const retrySync = (r) => {
    api.post(`/production/records/${r.id}/retry-sync`)
      .then((res) => {
        if (res.data.inventory_sync_status !== 'SYNCED') {
          alert(res.data.inventory_sync_error || 'Record is still not synced. Check Tare Weight Settings.')
        }
        load()
      })
      .catch((e) => alert('Retry failed: ' + (e.response?.data?.detail || e.message)))
  }

  // Preview only: the recalculation endpoint is never called with dry_run=false
  // from the UI. The detailed scope is shown for review; performing the real
  // recalculation requires an explicit, separately approved action.
  const recalculateTareMissing = async () => {
    if (recalcBusy) return
    setRecalcBusy(true)
    setRecalcResult(null)
    try {
      const res = await api.post('/production/records/recalculate-tare-missing', null, { params: { dry_run: true } })
      setRecalcResult(res.data || {})
    } catch (e) {
      setRecalcResult({ error: e.response?.data?.detail || e.message })
    } finally {
      setRecalcBusy(false)
    }
  }

  const removeRecord = (r) => {
    if (!window.confirm(`Delete production record for Box ${r.box_number} (${r.product_name}, ${r.size})?${r.inventory_sync_status === 'SYNCED' ? ' Its stock movement will be reversed.' : ''}`)) return
    api.delete(`/production/records/${r.id}`)
      .then(() => load())
      .catch((e) => alert('Delete failed: ' + (e.response?.data?.detail || e.message)))
  }

  const openEdit = (r) => {
    setEditForm({
      id: r.id, product_name: r.product_name || '', machine_plu_name: r.machine_plu_name || '',
      size: r.size || '', category: r.category || 'REGULAR', grade_type: r.grade_type || 'UNKNOWN',
      core_size_mm: r.core_size_mm ?? '', grade: r.grade || '', micron: r.micron || '',
      box_number: r.box_number || '', gross_weight: r.gross_weight ?? '',
      tare_weight: r.tare_weight ?? '', remark: r.remark || '',
    })
    setEditError('')
    setShowEdit(true)
  }

  const saveEdit = async () => {
    setEditError('')
    const gross = Number(editForm.gross_weight)
    if (!Number.isFinite(gross) || gross <= 0) { setEditError('Gross Weight must be greater than 0.'); return }
    const tareRaw = editForm.tare_weight ?? ''
    const tare = tareRaw === '' ? null : Number(tareRaw)
    if (tare !== null && (!Number.isFinite(tare) || tare < 0)) { setEditError('Tare Weight cannot be negative.'); return }
    const net = tare === null ? null : gross - tare
    if (net !== null && net < 0) { setEditError(`Net Weight cannot be negative (Gross ${fmtWt(gross)} − Tare ${fmtWt(tare)}). Reduce the tare.`); return }
    const coreRaw = editForm.core_size_mm ?? ''
    const core = coreRaw === '' ? null : Number(coreRaw)
    if (core !== null && (!Number.isInteger(core) || core <= 0)) { setEditError('Core Size must be a positive whole number in mm.'); return }
    setEditSaving(true)
    try {
      const patch = {
        product_name: String(editForm.product_name || '').trim() || undefined,
        machine_plu_name: String(editForm.machine_plu_name || '').trim() || undefined,
        size: String(editForm.size || '').trim() || undefined,
        category: editForm.category || undefined,
        grade_type: editForm.grade_type || undefined,
        grade: editForm.grade || undefined,
        micron: editForm.micron || undefined,
        box_number: String(editForm.box_number || '').trim() || undefined,
        gross_weight: gross,
        remark: editForm.remark || '',
      }
      if (core !== null) patch.core_size_mm = core
      if (tare !== null) patch.tare_weight = tare
      await api.patch(`/production/records/${editForm.id}`, patch)
      setShowEdit(false)
      load()
    } catch (e) {
      setEditError(e.response?.data?.detail || e.message)
    } finally {
      setEditSaving(false)
    }
  }

  const eGross = Number(editForm.gross_weight) || 0
  const eTareRaw = editForm.tare_weight ?? ''
  const eTare = eTareRaw === '' ? null : Number(eTareRaw)
  const eNet = eTare === null ? null : eGross - eTare

  const openManual = (r) => {
    setManualForm({
      id: r.id, gross_weight: r.gross_weight, box_number: r.box_number,
      tare_weight: '', save_for_future: false, notes: '',
      grade_type: r.grade_type, category: r.category,
      film_width_mm: r.film_width_mm, core_size_mm: r.core_size_mm,
    })
    setManualError('')
    setShowManual(true)
  }

  const saveManual = async () => {
    setManualError('')
    const gross = Number(manualForm.gross_weight)
    const tareRaw = manualForm.tare_weight ?? ''
    const tare = Number(tareRaw)
    if (tareRaw === '' || !Number.isFinite(tare) || tare <= 0) { setManualError('Enter a Tare Weight greater than 0.'); return }
    const net = gross - tare
    if (net < 0) { setManualError(`Net Weight cannot be negative (Gross ${fmtWt(gross)} − Tare ${fmtWt(tare)}). Reduce the tare.`); return }
    setManualSaving(true)
    try {
      const body = { tare_weight: tare, save_for_future: !!manualForm.save_for_future, notes: manualForm.notes || '' }
      if (manualForm.save_for_future) {
        if (manualForm.grade_type && manualForm.grade_type !== 'UNKNOWN') body.grade_type = manualForm.grade_type
        if (manualForm.category && manualForm.category !== 'PRINTING') body.category = manualForm.category
        if (manualForm.film_width_mm) body.film_width_mm = Number(manualForm.film_width_mm)
        if (manualForm.core_size_mm) body.core_size_mm = Number(manualForm.core_size_mm)
      }
      await api.post(`/production/records/${manualForm.id}/manual-tare`, body)
      setShowManual(false)
      load()
    } catch (e) {
      setManualError(e.response?.data?.detail || e.message)
    } finally {
      setManualSaving(false)
    }
  }

  const mGross = Number(manualForm.gross_weight) || 0
  const mTareRaw = manualForm.tare_weight ?? ''
  const mTare = mTareRaw === '' ? null : Number(mTareRaw)
  const mNet = mTare === null ? null : mGross - mTare

  const setFilter = (patch) => { setFilters((f) => ({ ...f, ...patch })); setPage(1) }
  const hasFilters = FILTER_KEYS.some((k) => filters[k])
  const activeFilterCount = FILTER_KEYS.filter((k) => filters[k]).length
  const totalPages = Math.max(1, Math.ceil(total / pageSize))

  const cols = [
    { key: 'production_date', label: 'Date', render: (r) => r.production_date || '—' },
    { key: 'weighing_date', label: 'Weighing Date (IST)', render: (r) => <span className="tabular-nums">{weighDate(r)}</span> },
    { key: 'weighing_time', label: 'Weighing Time (IST)', render: (r) => <span className="tabular-nums">{weighTime(r)}</span> },
    { key: 'box_number', label: 'Box No', render: (r) => <span className="font-semibold tabular-nums">{r.box_number}</span> },
    { key: 'barcode', label: 'Barcode', render: (r) => <span className="font-mono text-xs">{r.barcode || '—'}</span> },
    { key: 'product_name', label: 'Product', render: (r) => <span className="font-medium">{r.product_name || r.machine_plu_name || r.product?.model || '—'}</span> },
    { key: 'size', label: 'Film Size', render: (r) => r.size || '—' },
    { key: 'core_size_mm', label: 'Core', render: (r) => r.core_size_mm ? `${r.core_size_mm} mm` : '—' },
    { key: 'grade', label: 'Grade', render: (r) => r.grade || '—' },
    { key: 'micron', label: 'Micron', render: (r) => r.micron || '—' },
    { key: 'gross_weight', label: 'Gross', render: (r) => <span className="tabular-nums">{fmtWt(r.gross_weight)}</span> },
    { key: 'tare_weight', label: 'Tare', render: (r) => <span className="tabular-nums">{fmtWt(r.tare_weight)}</span> },
    { key: 'net_weight', label: 'Net', render: (r) => <span className="font-semibold text-green-700 tabular-nums">{fmtWt(r.net_weight)}</span> },
    { key: 'record_status', label: 'Record', render: (r) => <RecordStatusBadge status={r.record_status} /> },
    { key: 'inventory_sync_status', label: 'Inv. Sync', render: (r) => (
      <span title={r.inventory_sync_error || ''}><SyncBadge status={r.inventory_sync_status} /></span>
    )},
    { key: 'source', label: 'Source', render: (r) => <span className="text-xs text-slate-500">{r.source === 'SIMULATION' ? 'Simulation' : r.source === 'MANUAL' ? 'Manual' : r.source === 'MACHINE_API' ? 'Machine' : '—'}</span> },
    { key: 'remark', label: 'Remark', render: (r) => <span className="text-slate-500 text-xs max-w-[14rem] truncate block" title={r.remark || ''}>{r.remark || '—'}</span> },
    { key: 'actions', label: '', render: (r) => (
      <div className="flex items-center gap-0.5">
        {(canWrite || canManage) && (
          <button onClick={(e) => { e.stopPropagation(); openEdit(r) }} className="text-slate-400 hover:text-blue-600 p-1 hover:bg-blue-50 rounded" title="Edit record"><Pencil size={14} /></button>
        )}
        {(canWrite || canManage) && r.record_status === 'TARE_MISSING' && (
          <button onClick={(e) => { e.stopPropagation(); openManual(r) }} className="text-amber-500 hover:text-amber-700 p-1 hover:bg-amber-50 rounded" title="Enter manual tare"><Scale size={14} /></button>
        )}
        {r.inventory_sync_status !== 'SYNCED' && canWrite && (
          <button onClick={(e) => { e.stopPropagation(); retrySync(r) }} className="text-slate-400 hover:text-blue-600 p-1 hover:bg-blue-50 rounded" title={r.inventory_sync_error || 'Retry inventory sync'}><RotateCcw size={14} /></button>
        )}
        {canManage && (
          <button onClick={(e) => { e.stopPropagation(); removeRecord(r) }} className="text-slate-400 hover:text-red-600 p-1 hover:bg-red-50 rounded" title="Delete (reverses stock)"><Trash2 size={14} /></button>
        )}
      </div>
    )},
  ]

  return (
    <div className="space-y-4">
      {/* Overview */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <StatCard label="Total Boxes" value={summary ? fmtNum(summary.total_boxes) : '—'} icon={Scale} iconClass="bg-blue-50 text-blue-600" />
        <StatCard label="Total Gross Weight" value={summary ? fmtWt(summary.total_gross_weight) : '—'} icon={Scale} iconClass="bg-slate-100 text-slate-600" />
        <StatCard label="Total Tare Weight" value={summary ? fmtWt(summary.total_tare_weight) : '—'} icon={Scale} iconClass="bg-amber-50 text-amber-600" />
        <StatCard label="Total Net Weight" value={summary ? fmtWt(summary.total_net_weight) : '—'} icon={CheckCircle2} iconClass="bg-green-50 text-green-600" valueClass="text-green-600" />
      </div>

      {summary?.tare_missing_count > 0 && summary?.note && (
        <div className="rounded-lg bg-blue-50 border border-blue-200 text-blue-800 px-4 py-2.5 text-sm flex items-start gap-2">
          <Info size={16} className="mt-0.5 shrink-0" />
          <span>{summary.note}</span>
        </div>
      )}

      {/* Record readiness breakdown (Gross includes Tare Missing records) */}
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <ReadinessCard label="Ready" value={summary?.ready} tone="border-green-200 bg-green-50/70 text-green-700" />
        <ReadinessCard label="Tare Missing" value={summary?.tare_missing} tone="border-amber-200 bg-amber-50/70 text-amber-700" />
      </div>

      {/* Sync / attention status */}
      <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
        <div className="rounded-xl border border-green-200 bg-green-50/70 px-4 py-3">
          <div className="text-[0.6875rem] font-semibold uppercase tracking-wide text-green-700">Synced</div>
          <div className="text-xl font-bold text-green-700 tabular-nums mt-0.5">{summary ? fmtNum(summary.synced) : '—'}</div>
        </div>
        <div className="rounded-xl border border-amber-200 bg-amber-50/70 px-4 py-3">
          <div className="text-[0.6875rem] font-semibold uppercase tracking-wide text-amber-700">Pending Sync</div>
          <div className="text-xl font-bold text-amber-700 tabular-nums mt-0.5">{summary ? fmtNum(summary.sync_pending) : '—'}</div>
        </div>
        <div className="rounded-xl border border-red-200 bg-red-50/70 px-4 py-3">
          <div className="text-[0.6875rem] font-semibold uppercase tracking-wide text-red-700">Sync Failed</div>
          <div className="text-xl font-bold text-red-700 tabular-nums mt-0.5">{summary ? fmtNum(summary.sync_failed) : '—'}</div>
        </div>
      </div>

      {summary && (breakdownBoxes(summary.tare_missing) > 0 || summary.sync_failed > 0) && (
        <div className="rounded-lg bg-amber-50 border border-amber-200 text-amber-800 px-4 py-2.5 text-sm flex items-start gap-2">
          <AlertTriangle size={16} className="mt-0.5 shrink-0" />
          <span>
            {breakdownBoxes(summary.tare_missing) > 0 && <><b>{fmtNum(breakdownBoxes(summary.tare_missing))}</b> record(s) missing tare (net not calculated). Use <b>Manual Tare</b> or configure <b>Tare Weight Settings</b>. </>}
            {summary.sync_failed > 0 && <><b>{summary.sync_failed}</b> record(s) failed inventory posting — use Retry Sync.</>}
          </span>
        </div>
      )}

      {recalcResult && (
        <div className="rounded-lg bg-slate-50 border border-slate-200 px-4 py-3 text-xs text-slate-700">
          <div className="font-semibold text-slate-700 mb-1.5 flex items-center gap-1.5"><Info size={13} /> Recalculation preview (dry run — no changes applied)</div>
          {recalcResult.error
            ? <div className="text-red-600">{recalcResult.error}</div>
            : (
              <div className="flex flex-wrap gap-x-5 gap-y-1 tabular-nums">
                <span>Scope: <b>{fmtNum(recalcResult.scope_count ?? 0)}</b></span>
                <span>Eligible: <b>{fmtNum((recalcResult.eligible_ids || []).length || recalcResult.eligible_count || 0)}</b></span>
                <span>Manual review: <b>{fmtNum((recalcResult.manual_review_ids || []).length || recalcResult.manual_review_count || 0)}</b></span>
              </div>
            )}
          <div className="text-slate-400 mt-1.5">Actual recalculation requires approval — this preview made no changes.</div>
        </div>
      )}

      <Card title="Box-wise Production Records" subtitle="Permanent packing records from weighing machine, simulation, or manual entry"
        actions={
          <div className="flex items-center gap-2 flex-wrap">
            {canManage && <button onClick={recalculateTareMissing} disabled={recalcBusy} className="btn btn-secondary"><RefreshCw size={15} /> {recalcBusy ? 'Checking…' : 'Preview Tare Recalc'}</button>}
            <button onClick={() => downloadFile(`/production/records/report/csv${buildQuery(filters)}`, 'production_records.csv')} className="btn btn-secondary"><Download size={15} /> Export CSV</button>
            <button onClick={load} className="btn btn-secondary"><RefreshCw size={15} /> Refresh</button>
            {canWrite && <button onClick={openNew} className="btn btn-primary"><Plus size={15} /> New Record</button>}
          </div>
        }>
        {/* Filters */}
        <div className="rounded-xl border border-slate-200 bg-slate-50/60 p-4 mb-4">
          <div className="flex items-center justify-between mb-3">
            <div className="text-xs font-semibold uppercase tracking-wide text-slate-500">Filters</div>
            <div className="flex items-center gap-2">
              {hasFilters && <span className="text-xs text-slate-500">{activeFilterCount} active</span>}
              {hasFilters && <button onClick={() => { setFilters(EMPTY_FILTERS); setPage(1) }} className="btn btn-secondary btn-sm">Clear all</button>}
            </div>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 gap-3">
            <div className="xl:col-span-2">
              <label className="block text-xs text-slate-500 mb-1">Search</label>
              <div className="relative flex items-center">
                <Search size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400 pointer-events-none z-10" />
                <input value={filters.search} onChange={(e) => setFilter({ search: e.target.value })} placeholder="Box no, barcode, product…" className="input w-full placeholder:text-slate-400" style={{ paddingLeft: '2.5rem' }} />
              </div>
            </div>
            <div>
              <label className="block text-xs text-slate-500 mb-1">Product</label>
              <select value={filters.product_id} onChange={(e) => setFilter({ product_id: e.target.value ? Number(e.target.value) : '' })} className="input w-full">
                <option value="">All products</option>
                {products.map((p) => <option key={p.id} value={p.id}>{p.model}</option>)}
              </select>
            </div>
            <div>
              <label className="block text-xs text-slate-500 mb-1">Size</label>
              <select value={filters.size} onChange={(e) => setFilter({ size: e.target.value })} className="input w-full">
                <option value="">All sizes</option>
                {sizes.map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
            </div>
            <div>
              <label className="block text-xs text-slate-500 mb-1">Sync Status</label>
              <select value={filters.sync_status} onChange={(e) => setFilter({ sync_status: e.target.value })} className="input w-full">
                <option value="">All</option>
                <option value="SYNCED">Synced</option>
                <option value="PENDING">Pending</option>
                <option value="FAILED">Failed</option>
              </select>
            </div>
            <div>
              <label className="block text-xs text-slate-500 mb-1">Category</label>
              <select value={filters.category} onChange={(e) => setFilter({ category: e.target.value })} className="input w-full">
                <option value="">All categories</option>
                {CATEGORY_OPTIONS.map((o) => <option key={o} value={o}>{labelOf(o)}</option>)}
              </select>
            </div>
            <div>
              <label className="block text-xs text-slate-500 mb-1">Grade Type</label>
              <select value={filters.grade_type} onChange={(e) => setFilter({ grade_type: e.target.value })} className="input w-full">
                <option value="">All grade types</option>
                {GRADE_TYPE_OPTIONS.map((o) => <option key={o} value={o}>{labelOf(o)}</option>)}
              </select>
            </div>
            <div>
              <label className="block text-xs text-slate-500 mb-1">Variant</label>
              <select value={filters.variant} onChange={(e) => setFilter({ variant: e.target.value })} className="input w-full">
                <option value="">All variants</option>
                {VARIANT_OPTIONS.map((o) => <option key={o} value={o}>{o}</option>)}
              </select>
            </div>
            <div>
              <label className="block text-xs text-slate-500 mb-1">Record Status</label>
              <select value={filters.record_status} onChange={(e) => setFilter({ record_status: e.target.value })} className="input w-full">
                <option value="">All records</option>
                {RECORD_STATUS_OPTIONS.map((o) => <option key={o} value={o}>{labelOf(o)}</option>)}
              </select>
            </div>
            <div className="xl:col-span-1 sm:col-span-2 lg:col-span-3 xl:col-span-6">
              <label className="block text-xs text-slate-500 mb-1">Production Date Range</label>
              <div className="flex items-center gap-2 flex-wrap">
                <input type="date" value={filters.date_from} onChange={(e) => setFilter({ date_from: e.target.value })} className="input w-44" />
                <span className="text-slate-400 text-xs">to</span>
                <input type="date" value={filters.date_to} onChange={(e) => setFilter({ date_to: e.target.value })} className="input w-44" />
              </div>
            </div>
          </div>
        </div>

        {/* Records table */}
        <div className="flex items-center justify-between mb-2">
          <div className="text-sm font-semibold text-slate-700">Records</div>
          <div className="text-xs text-slate-500">{loading ? 'Loading…' : `Showing ${items.length} of ${total} record(s)`}</div>
        </div>
        {loading ? <Loading /> : error ? <Empty text={error} /> : items.length === 0
          ? <Empty text={hasFilters ? 'No records match the current filters.' : 'No production records yet — records arrive from the weighing machine, simulation or manual entry.'} />
          : <Table columns={cols} data={items} keyField="id" stickyColumns={['product_name']}
              onRowClick={(r) => { setDetailRecord(r); setShowDetails(true) }} />}

        {/* Pagination — CSV export uses buildQuery() and is independent of page/page_size */}
        <div className="flex items-center justify-between flex-wrap gap-2 mt-3 pt-3 border-t border-slate-100">
          <div className="text-xs text-slate-500">
            {total > 0 ? `Showing ${fmtNum((page - 1) * pageSize + 1)}–${fmtNum(Math.min(page * pageSize, total))} of ${fmtNum(total)}` : 'No records'}
          </div>
          <div className="flex items-center gap-2">
            <span className="text-xs text-slate-600">Page {page} of {totalPages}</span>
            <select value={pageSize} onChange={(e) => { setPageSize(Number(e.target.value)); setPage(1) }} className="input w-28 py-1 text-xs" title="Rows per page">
              <option value={25}>25 / page</option>
              <option value={50}>50 / page</option>
              <option value={100}>100 / page</option>
              <option value={200}>200 / page</option>
            </select>
            <button onClick={() => setPage((p) => Math.max(1, p - 1))} disabled={page <= 1} className="btn btn-secondary btn-sm">Prev</button>
            <button onClick={() => setPage((p) => p + 1)} disabled={page >= totalPages} className="btn btn-secondary btn-sm">Next</button>
          </div>
        </div>
      </Card>

      {/* Manual record entry modal */}
      <Modal open={showForm} title="New Production Record" subtitle="Manual box entry — validated and synced exactly like machine data"
        onClose={() => setShowForm(false)} wide
        footer={<>
          <button onClick={() => setShowForm(false)} className="btn btn-secondary">Cancel</button>
          <button onClick={saveRecord} disabled={saving} className="btn btn-primary">{saving ? 'Saving…' : 'Save Record'}</button>
        </>}>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-sm">
          {formError && (
            <div className="sm:col-span-2 rounded-lg bg-red-50 border border-red-200 text-red-700 px-3 py-2 text-xs">{formError}</div>
          )}
          <div className="sm:col-span-2"><label className="block text-slate-500 text-xs mb-1">Product <span className="text-red-500">*</span></label>
            <SearchSelect
              options={products.map((p) => ({ id: p.id, label: p.model }))}
              value={form.product_id}
              initialLabel={!form.product_id ? (form.product || '') : ''}
              placeholder="Type to search or enter a product name"
              onChange={(id, manual) => {
                if (id) {
                  const mm = products.find((p) => p.id === id)
                  setForm((f) => ({ ...f, product_id: id, product: mm?.model || '', item_code: mm?.item_code || f.item_code || '' }))
                } else {
                  setForm((f) => ({ ...f, product_id: null, product: manual }))
                }
              }}
            /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Film Size <span className="text-red-500">*</span></label>
            <SearchSelect
              options={sizes.map((s) => ({ id: s, label: s }))}
              value={form.size}
              placeholder="e.g. 500 — printed film size"
              onChange={(id, manual) => setForm((f) => ({ ...f, size: id || manual }))}
            /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Core Size (mm)</label>
            <input type="number" min="1" step="1" value={form.core_size_mm ?? ''} onChange={(e) => setForm({ ...form, core_size_mm: e.target.value })} className="input" placeholder="6 / 10 / 12 — optional for legacy settings" /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Grade</label>
            <input value={form.grade || ''} onChange={(e) => setForm({ ...form, grade: e.target.value })} className="input" placeholder="e.g. Higher" /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Micron</label>
            <input value={form.micron || ''} onChange={(e) => setForm({ ...form, micron: e.target.value })} className="input" placeholder="e.g. 4500" /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Production Date</label>
            <input type="date" value={form.production_date || today()} onChange={(e) => setForm({ ...form, production_date: e.target.value })} className="input" /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Box Number <span className="text-red-500">*</span></label>
            <input value={form.box_number || ''} onChange={(e) => setForm({ ...form, box_number: e.target.value })} className="input" placeholder="e.g. 1" /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Barcode</label>
            <input value={form.barcode || ''} onChange={(e) => setForm({ ...form, barcode: e.target.value })} className="input" placeholder="Unique box barcode (optional)" /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Gross Weight (kg) <span className="text-red-500">*</span></label>
            <input type="number" min="0" step="0.001" value={form.gross_weight ?? ''} onChange={(e) => setForm({ ...form, gross_weight: e.target.value })} className="input" placeholder="e.g. 26.500" /></div>
          <div className="sm:col-span-2"><label className="block text-slate-500 text-xs mb-1">Remark</label>
            <textarea value={form.remark || ''} onChange={(e) => setForm({ ...form, remark: e.target.value })} className="input" rows={2} /></div>
          <div className="sm:col-span-2 text-xs text-slate-400">
            Net Weight = Gross Weight − Tare Weight (from Tare Weight Settings for Film Size + Core Size). Only Net Weight is posted to Finished Goods stock, exactly once per box.
          </div>
        </div>
      </Modal>

      {/* Compact record detail view (row click) */}
      <Modal open={showDetails} title="Production Record Details"
        subtitle={detailRecord ? `Box ${detailRecord.box_number} · ${detailRecord.product_name || '—'}` : ''}
        onClose={() => setShowDetails(false)} wide>
        {detailRecord && (
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-x-4 gap-y-3">
            <DetailField label="Product (sticker PLU)" value={detailRecord.product_name} span />
            <DetailField label="Machine PLU Name" value={detailRecord.machine_plu_name} span />
            <DetailField label="Master Product Model" value={detailRecord.product?.model} />
            <DetailField label="Box No" value={detailRecord.box_number} />
            <DetailField label="Film Size" value={detailRecord.size} />
            <DetailField label="Category" value={labelOf(detailRecord.category)} />
            <DetailField label="Grade Type" value={labelOf(detailRecord.grade_type)} />
            <DetailField label="Core Size" value={detailRecord.core_size_mm ? `${detailRecord.core_size_mm} mm` : null} />
            <DetailField label="Grade" value={detailRecord.grade} />
            <DetailField label="Micron" value={detailRecord.micron} />
            <DetailField label="Film Width" value={detailRecord.film_width_mm ? `${detailRecord.film_width_mm} mm` : null} />
            <DetailField label="Gross" value={fmtWt(detailRecord.gross_weight)} />
            <DetailField label="Tare" value={fmtWt(detailRecord.tare_weight)} />
            <DetailField label="Net" value={fmtWt(detailRecord.net_weight)} />
            <DetailField label="Tare Source" value={detailRecord.tare_source} />
            <DetailField label="Record Status"><RecordStatusBadge status={detailRecord.record_status} /></DetailField>
            <DetailField label="Inventory Sync"><SyncBadge status={detailRecord.inventory_sync_status} /></DetailField>
            <DetailField label="Transaction UID" value={detailRecord.transaction_uid} span />
            <DetailField label="Remark" value={detailRecord.remark} span />
            <DetailField label="Created At" value={detailRecord.created_at ? new Date(detailRecord.created_at).toLocaleString() : null} span />
          </div>
        )}
      </Modal>

      {/* Edit record */}
      <Modal open={showEdit} title="Edit Production Record" subtitle="Sticker PLU is preserved — changes are validated and reposted by the backend"
        onClose={() => setShowEdit(false)} wide
        footer={<>
          <button onClick={() => setShowEdit(false)} className="btn btn-secondary">Cancel</button>
          <button onClick={saveEdit} disabled={editSaving} className="btn btn-primary">{editSaving ? 'Saving…' : 'Save Changes'}</button>
        </>}>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-sm">
          {editError && <div className="sm:col-span-2 rounded-lg bg-red-50 border border-red-200 text-red-700 px-3 py-2 text-xs">{editError}</div>}
          <div className="sm:col-span-2"><label className="block text-slate-500 text-xs mb-1">Product (sticker PLU)</label>
            <input value={editForm.product_name ?? ''} onChange={(e) => setEditForm({ ...editForm, product_name: e.target.value })} className="input" /></div>
          <div className="sm:col-span-2"><label className="block text-slate-500 text-xs mb-1">Machine PLU Name</label>
            <input value={editForm.machine_plu_name ?? ''} onChange={(e) => setEditForm({ ...editForm, machine_plu_name: e.target.value })} className="input" /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Film Size</label>
            <input value={editForm.size ?? ''} onChange={(e) => setEditForm({ ...editForm, size: e.target.value })} className="input" /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Category</label>
            <select value={editForm.category ?? ''} onChange={(e) => setEditForm({ ...editForm, category: e.target.value })} className="input w-full">
              {CATEGORY_OPTIONS.map((o) => <option key={o} value={o}>{labelOf(o)}</option>)}
            </select></div>
          <div><label className="block text-slate-500 text-xs mb-1">Grade Type</label>
            <select value={editForm.grade_type ?? ''} onChange={(e) => setEditForm({ ...editForm, grade_type: e.target.value })} className="input w-full">
              {GRADE_TYPE_OPTIONS.map((o) => <option key={o} value={o}>{labelOf(o)}</option>)}
            </select></div>
          <div><label className="block text-slate-500 text-xs mb-1">Core Size (mm)</label>
            <input type="number" min="1" step="1" value={editForm.core_size_mm ?? ''} onChange={(e) => setEditForm({ ...editForm, core_size_mm: e.target.value })} className="input" /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Grade</label>
            <input value={editForm.grade ?? ''} onChange={(e) => setEditForm({ ...editForm, grade: e.target.value })} className="input" /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Micron</label>
            <input value={editForm.micron ?? ''} onChange={(e) => setEditForm({ ...editForm, micron: e.target.value })} className="input" /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Box Number</label>
            <input value={editForm.box_number ?? ''} onChange={(e) => setEditForm({ ...editForm, box_number: e.target.value })} className="input" /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Gross Weight (kg)</label>
            <input type="number" min="0" step="0.001" value={editForm.gross_weight ?? ''} onChange={(e) => setEditForm({ ...editForm, gross_weight: e.target.value })} className="input" /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Tare Weight (kg)</label>
            <input type="number" min="0" step="0.001" value={editForm.tare_weight ?? ''} onChange={(e) => setEditForm({ ...editForm, tare_weight: e.target.value })} className="input" /></div>
          <div className={`sm:col-span-2 rounded-lg border px-3 py-2 text-xs tabular-nums ${eNet !== null && eNet < 0 ? 'bg-red-50 border-red-200 text-red-700' : 'bg-slate-50 border-slate-200 text-slate-600'}`}>
            Gross {fmtWt(eGross)} · Tare {eTare === null ? '—' : fmtWt(eTare)} · Net <b className={eNet !== null && eNet < 0 ? '' : 'text-green-700'}>{eNet === null ? '—' : fmtWt(eNet)}</b>
            {eNet !== null && eNet < 0 && <span className="ml-2">Net cannot be negative.</span>}
          </div>
          <div className="sm:col-span-2"><label className="block text-slate-500 text-xs mb-1">Remark</label>
            <textarea value={editForm.remark ?? ''} onChange={(e) => setEditForm({ ...editForm, remark: e.target.value })} className="input" rows={2} /></div>
        </div>
      </Modal>

      {/* Manual tare for TARE_MISSING records */}
      <Modal open={showManual} title="Enter Manual Tare"
        subtitle={manualForm.box_number ? `Box ${manualForm.box_number} · net will be calculated from this tare` : ''}
        onClose={() => setShowManual(false)}
        footer={<>
          <button onClick={() => setShowManual(false)} className="btn btn-secondary">Cancel</button>
          <button onClick={saveManual} disabled={manualSaving} className="btn btn-primary">{manualSaving ? 'Saving…' : 'Apply Manual Tare'}</button>
        </>}>
        <div className="grid grid-cols-1 gap-3 text-sm">
          {manualError && <div className="rounded-lg bg-red-50 border border-red-200 text-red-700 px-3 py-2 text-xs">{manualError}</div>}
          <div><label className="block text-slate-500 text-xs mb-1">Gross Weight (read-only)</label>
            <input value={mGross} readOnly className="input bg-slate-50 tabular-nums" /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Tare Weight (kg) <span className="text-red-500">*</span></label>
            <input type="number" min="0" step="0.001" value={manualForm.tare_weight ?? ''} onChange={(e) => setManualForm({ ...manualForm, tare_weight: e.target.value })} className="input" placeholder="Greater than 0" /></div>
          <div className={`rounded-lg border px-3 py-2 text-xs tabular-nums ${mNet !== null && mNet < 0 ? 'bg-red-50 border-red-200 text-red-700' : 'bg-green-50 border-green-200 text-green-700'}`}>
            Calculated Net = Gross {fmtWt(mGross)} − Tare {mTare === null ? '—' : fmtWt(mTare)} = <b>{mNet === null ? '—' : fmtWt(mNet)}</b>
            {mNet !== null && mNet < 0 && <div className="mt-1">Net cannot be negative — reduce the tare.</div>}
          </div>
          <label className="flex items-start gap-2 text-xs text-slate-600 cursor-pointer">
            <input type="checkbox" checked={!!manualForm.save_for_future} onChange={(e) => setManualForm({ ...manualForm, save_for_future: e.target.checked })} className="mt-0.5" />
            <span>Save this tare setting for future transactions?</span>
          </label>
          <div><label className="block text-slate-500 text-xs mb-1">Notes</label>
            <textarea value={manualForm.notes ?? ''} onChange={(e) => setManualForm({ ...manualForm, notes: e.target.value })} className="input" rows={2} placeholder="Reason / reference for the manual tare" /></div>
          <div className="text-[11px] text-slate-400">Tare must be greater than 0 and the resulting Net Weight must not be negative.</div>
        </div>
      </Modal>
    </div>
  )
}

function buildQuery(f) {
  // CSV export covers every filtered record; pagination is deliberately omitted.
  const p = filterParams(f)
  delete p.page
  delete p.page_size
  const qs = Object.entries(p).filter(([, v]) => v !== null && v !== undefined && v !== '').map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join('&')
  return qs ? `?${qs}` : ''
}

// ---------------------------------------------------------------------------
// 2. Production Summary (size-wise + date-wise, box-wise records)
// ---------------------------------------------------------------------------
export function ProductionSummaryTab({ products }) {
  const [items, setItems] = useState([])
  const [totals, setTotals] = useState(null)
  const [daily, setDaily] = useState([])
  const [dailyTotals, setDailyTotals] = useState(null)
  const [txns, setTxns] = useState([])
  const [summary, setSummary] = useState(null)
  const [groups, setGroups] = useState({ category: [], grade_type: [], variant: [], film_size: [], date: [] })
  const [allRecords, setAllRecords] = useState([])
  const [loading, setLoading] = useState(true)
  const [productId, setProductId] = useState('')
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [reportMonth, setReportMonth] = useState(today().slice(0, 7))

  const params = {
    product_id: productId || undefined,
    date_from: dateFrom || undefined,
    date_to: dateTo || undefined,
  }
  const load = () => {
    setLoading(true)
    const group = (by) => api.get('/production/records/grouped-summary', { params: { ...params, group_by: by } })
    return Promise.all([
      api.get('/production/records/summary', { params }),
      api.get('/production/records/size-summary', { params }),
      api.get('/production/records/daily-summary', { params }),
      group('category'),
      group('grade_type'),
      group('variant'),
      group('film_size'),
      group('date'),
      api.get('/production/records', { params: { ...params, page_size: 500 } }),
      api.get('/production/machine/transactions', { params: { page_size: 100 } }),
    ])
      .then(([sum, s, d, gc, gg, gv, gf, gd, rec, t]) => {
        setSummary(sum.data || null)
        setItems(s.data.items || []); setTotals(s.data.totals || null)
        setDaily(d.data.items || []); setDailyTotals(d.data.totals || null)
        setGroups({
          category: gc.data.items || [], grade_type: gg.data.items || [],
          variant: gv.data.items || [], film_size: gf.data.items || [], date: gd.data.items || [],
        })
        setAllRecords(rec.data.items || [])
        setTxns(t.data.items || [])
      })
      .catch(() => {
        setSummary(null)
        setItems([]); setTotals(null); setDaily([]); setDailyTotals(null); setTxns([])
        setGroups({ category: [], grade_type: [], variant: [], film_size: [], date: [] })
        setAllRecords([])
      })
      .finally(() => setLoading(false))
  }
  useEffect(() => { load() }, [productId, dateFrom, dateTo])

  const sizeCols = [
    { key: 'size', label: 'Size', render: (r) => <span className="font-medium">{r.size}</span> },
    { key: 'total_boxes', label: 'Total Boxes', render: (r) => <span className="font-semibold tabular-nums">{fmtNum(r.total_boxes)}</span> },
    { key: 'total_gross_weight', label: 'Gross Weight', render: (r) => <span className="tabular-nums">{fmtWt(r.total_gross_weight)}</span> },
    { key: 'total_tare_weight', label: 'Tare Weight', render: (r) => <span className="tabular-nums">{fmtWt(r.total_tare_weight)}</span> },
    { key: 'total_net_weight', label: 'Net Weight', render: (r) => <span className="font-semibold text-green-700 tabular-nums">{fmtWt(r.total_net_weight)}</span> },
  ]
  const dailyCols = [
    { key: 'production_date', label: 'Production Date', render: (r) => <span className="font-medium">{r.production_date}</span> },
    { key: 'total_boxes', label: 'Total Boxes', render: (r) => <span className="font-semibold tabular-nums">{fmtNum(r.total_boxes)}</span> },
    { key: 'total_gross_weight', label: 'Gross Weight', render: (r) => <span className="tabular-nums">{fmtWt(r.total_gross_weight)}</span> },
    { key: 'total_tare_weight', label: 'Tare Weight', render: (r) => <span className="tabular-nums">{fmtWt(r.total_tare_weight)}</span> },
    { key: 'total_net_weight', label: 'Net Weight', render: (r) => <span className="font-semibold text-green-700 tabular-nums">{fmtWt(r.total_net_weight)}</span> },
  ]

  // Per-transaction activity: includes records still PENDING and failures that
  // never produced a record. Gross/Tare/Net are ERP snapshots, not estimates.
  const weighingTxnCols = [
    { key: 'weighing_date', label: 'Weighing Date (IST)', render: (r) => <span className="tabular-nums">{weighDate(r)}</span> },
    { key: 'weighing_time', label: 'Weighing Time (IST)', render: (r) => <span className="tabular-nums">{weighTime(r)}</span> },
    { key: 'box_number', label: 'Box', render: (r) => <span className="font-medium">{r.box_number || '—'}</span> },
    { key: 'gross_weight', label: 'Gross', render: (r) => <span className="tabular-nums">{fmtWt(r.gross_weight)}</span> },
    { key: 'tare_weight', label: 'Tare', render: (r) => <span className="tabular-nums">{fmtWt(r.tare_weight)}</span> },
    { key: 'net_weight', label: 'Net', render: (r) => <span className="font-semibold text-green-700 tabular-nums">{fmtWt(r.net_weight)}</span> },
    { key: 'status', label: 'Status', render: (r) => <Badge className={TXN_CLASS[r.status] || 'bg-slate-100 text-slate-600'} dot>{r.status}</Badge> },
    { key: 'weighed_at_source', label: 'Time Source', render: (r) => <span className="text-xs text-slate-500">{r.weighed_at_source || '—'}</span> },
  ]

  const boxCols = [
    { key: 'production_date', label: 'Date', render: (r) => <span className="tabular-nums text-xs">{r.production_date || '—'}</span> },
    { key: 'box_number', label: 'Box', render: (r) => <span className="font-semibold tabular-nums">{r.box_number || '—'}</span> },
    { key: 'product_name', label: 'Product (sticker PLU)', render: (r) => <span className="font-medium">{r.product_name || r.machine_plu_name || '—'}</span> },
    { key: 'size', label: 'Size', render: (r) => r.size || '—' },
    { key: 'category', label: 'Category', render: (r) => labelOf(r.category) },
    { key: 'grade_type', label: 'Grade Type', render: (r) => labelOf(r.grade_type) },
    { key: '_weights', label: 'G / T / N (kg)', render: (r) => (
      <span className="tabular-nums text-xs whitespace-nowrap">
        {fmtKg(r.gross_weight)} / {fmtKg(r.tare_weight)} / <b className="text-green-700">{fmtKg(r.net_weight)}</b>
      </span>
    )},
    { key: 'record_status', label: 'Status', render: (r) => <RecordStatusBadge status={r.record_status} /> },
  ]

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <StatCard label="Total Boxes" value={summary ? fmtNum(summary.total_boxes) : '—'} icon={Scale} iconClass="bg-violet-50 text-violet-600" />
        <StatCard label="Total Gross" value={summary ? fmtWt(summary.total_gross_weight) : '—'} icon={Scale} iconClass="bg-slate-100 text-slate-600" />
        <StatCard label="Total Tare" value={summary ? fmtWt(summary.total_tare_weight) : '—'} icon={Scale} iconClass="bg-amber-50 text-amber-600" />
        <StatCard label="Total Net" value={summary ? fmtWt(summary.total_net_weight) : '—'} icon={CheckCircle2} iconClass="bg-green-50 text-green-600" valueClass="text-green-600" />
      </div>

      {summary?.tare_missing_count > 0 && summary?.note && (
        <div className="rounded-lg bg-blue-50 border border-blue-200 text-blue-800 px-4 py-2.5 text-sm flex items-start gap-2">
          <Info size={16} className="mt-0.5 shrink-0" />
          <span>{summary.note}</span>
        </div>
      )}

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <ReadinessCard label="Ready" value={summary?.ready} tone="border-green-200 bg-green-50/70 text-green-700" />
        <ReadinessCard label="Tare Missing" value={summary?.tare_missing} tone="border-amber-200 bg-amber-50/70 text-amber-700" />
      </div>
      <Card title="Production Summary" subtitle="Box-wise production totals by size and by date"
        actions={
          <div className="flex items-center gap-2 flex-wrap">
            <select value={productId} onChange={(e) => setProductId(e.target.value ? Number(e.target.value) : '')} className="input w-48">
              <option value="">All products</option>
              {products.map((p) => <option key={p.id} value={p.id}>{p.model}</option>)}
            </select>
            <input type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} className="input w-40" title="From date" />
            <input type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} className="input w-40" title="To date" />
            <button onClick={load} className="btn btn-secondary"><RefreshCw size={15} /> Refresh</button>
          </div>
        }>
        {loading ? <Loading /> : items.length === 0
          ? <Empty text="No production records for the selected filters" />
          : (
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
              <div>
                <div className="text-xs font-semibold text-slate-500 uppercase tracking-wide mb-2">Size-wise Totals</div>
                <Table columns={sizeCols} data={items} keyField="size" dense />
                {totals && (
                  <div className="flex justify-end gap-5 mt-2 text-xs font-semibold text-slate-600">
                    <span>Boxes: <span className="tabular-nums">{fmtNum(totals.total_boxes)}</span></span>
                    <span className="text-green-700">Net: <span className="tabular-nums">{fmtWt(totals.total_net_weight)}</span></span>
                  </div>
                )}
              </div>
              <div>
                <div className="text-xs font-semibold text-slate-500 uppercase tracking-wide mb-2">Date-wise Totals</div>
                <Table columns={dailyCols} data={daily} keyField="production_date" dense />
                {dailyTotals && (
                  <div className="flex justify-end gap-5 mt-2 text-xs font-semibold text-slate-600">
                    <span>Days: <span className="tabular-nums">{fmtNum(dailyTotals.days)}</span></span>
                    <span>Boxes: <span className="tabular-nums">{fmtNum(dailyTotals.total_boxes)}</span></span>
                    <span className="text-green-700">Net: <span className="tabular-nums">{fmtWt(dailyTotals.total_net_weight)}</span></span>
                  </div>
                )}
              </div>
            </div>
          )}
      </Card>

      {/* Grouped views */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <Card title="By Grade Type" subtitle="Boxes and weights grouped by grade type">
          {loading ? <Loading /> : groups.grade_type.length === 0
            ? <Empty text="No data for the selected filters" />
            : <Table columns={groupedColumns('Grade Type')} data={groups.grade_type} dense />}
        </Card>
        <Card title="By Category" subtitle="Boxes and weights grouped by category">
          {loading ? <Loading /> : groups.category.length === 0
            ? <Empty text="No data for the selected filters" />
            : <Table columns={groupedColumns('Category')} data={groups.category} dense />}
        </Card>
        <Card title="By Product Variant" subtitle="Boxes and weights grouped by product variant">
          {loading ? <Loading /> : groups.variant.length === 0
            ? <Empty text="No data for the selected filters" />
            : <Table columns={groupedColumns('Variant')} data={groups.variant} dense />}
        </Card>
        <Card title="By Film Size" subtitle="Boxes and weights grouped by film size">
          {loading ? <Loading /> : groups.film_size.length === 0
            ? <Empty text="No data for the selected filters" />
            : <Table columns={groupedColumns('Film Size')} data={groups.film_size} dense />}
        </Card>
        <Card title="By Production Date" subtitle="Boxes and weights grouped by production date" className="lg:col-span-2">
          {loading ? <Loading /> : groups.date.length === 0
            ? <Empty text="No data for the selected filters" />
            : <Table columns={groupedColumns('Production Date')} data={groups.date} dense />}
        </Card>
      </div>

      {/* Complete box-wise records */}
      <Card title="Complete Box-wise Production Records" subtitle="Every box in the current filter set — sticker PLU, classification and weights">
        {loading ? <Loading /> : allRecords.length === 0
          ? <Empty text="No production records for the selected filters" />
          : <Table columns={boxCols} data={allRecords} keyField="id" dense />}
      </Card>

      <Card title="Weighing Transactions" subtitle="Per-transaction audit with exact weighing date/time (IST) — includes PENDING and FAILED transactions">
        {loading ? <Loading /> : txns.length === 0
          ? <Empty text="No weighing transactions received yet" />
          : <Table columns={weighingTxnCols} data={txns} keyField="transaction_uid" dense />}
      </Card>

      {/* Legacy movement-based monthly report export (data source unchanged —
          the same report also lives under Reports → Production). */}
      <Card title="Monthly Production Movement Report" subtitle="Quantity-based monthly report from production movements (existing report, export only)">
        <div className="flex items-center gap-2 flex-wrap text-sm">
          <input type="month" value={reportMonth} onChange={(e) => setReportMonth(e.target.value)} className="input w-40" />
          <button onClick={() => downloadFile(reportMonth ? `/reports/production/monthly/csv?month=${reportMonth}` : '/reports/production/monthly/csv', 'monthly_production.csv')} className="btn btn-secondary"><Download size={15} /> Download CSV</button>
          <span className="text-xs text-slate-400">Full visual report is available under Reports → Production.</span>
        </div>
      </Card>
    </div>
  )
}

// ---------------------------------------------------------------------------
// 3. Tare Weight Settings
// ---------------------------------------------------------------------------
export function TareWeightSettingsTab() {
  const { user } = useAuth()
  const canManage = ['admin', 'manager'].includes(user?.role)
  const [items, setItems] = useState([])
  const [loading, setLoading] = useState(true)
  const [showForm, setShowForm] = useState(false)
  const [form, setForm] = useState({})
  const [formError, setFormError] = useState('')
  // Automatic Tare Missing detection -> read-only preview -> explicit approval.
  const [notice, setNotice] = useState(null)
  const [preview, setPreview] = useState(null)
  const [showPreview, setShowPreview] = useState(false)
  const [previewBusy, setPreviewBusy] = useState(false)
  const [previewError, setPreviewError] = useState('')
  const [selected, setSelected] = useState([])
  const [detailRow, setDetailRow] = useState(null)
  const [approveBusy, setApproveBusy] = useState(false)
  const [recalcResult, setRecalcResult] = useState(null)

  const load = () => {
    setLoading(true)
    return api.get('/production/settings/tare-weights')
      .then((r) => setItems(r.data.items || []))
      .catch(() => setItems([]))
      .finally(() => setLoading(false))
  }
  useEffect(() => { load() }, [])

  const parseWidth = (s) => {
    const m = String(s || '').match(/\d+/)
    return m ? Number(m[0]) : null
  }

  const save = async () => {
    setFormError('')
    if (!form.size?.trim()) { setFormError('Film Size is required.'); return }
    const tw = Number(form.tare_weight)
    if (!tw || tw <= 0) { setFormError('Tare Weight must be greater than 0.'); return }
    // Core Size is optional ONLY for legacy settings. A blank value is never
    // treated as 0, and it never matches a core-specific setting.
    const rawCore = form.core_size_mm
    const core = rawCore === '' || rawCore === null || rawCore === undefined ? null : Number(rawCore)
    if (core !== null && (!Number.isInteger(core) || core <= 0)) {
      setFormError('Core Size must be a positive whole number in mm (e.g. 6, 10, 12).'); return
    }
    const rawWidth = form.film_width_mm
    const width = rawWidth === '' || rawWidth === null || rawWidth === undefined ? parseWidth(form.size) : Number(rawWidth)
    if (width === null || !Number.isFinite(width) || width <= 0) {
      setFormError('Film Width (mm) is required — enter it, or use a Film Size starting with a numeric width (e.g. 500).'); return
    }
    // Printing (PRK) reuses the Regular Hand Grade setting; never send it.
    const gradeType = (form.grade_type || 'HAND').toUpperCase()
    const category = (form.category || 'REGULAR').toUpperCase() === 'PRINTING'
      ? 'REGULAR' : (form.category || 'REGULAR').toUpperCase()
    const isActive = form.is_active !== false
    // Client-side guard against duplicate effective settings. The backend also
    // rejects these, but catching it here gives immediate feedback.
    const dup = items.find((it) => it.id !== form.id && it.is_active !== false && isActive &&
      String(it.grade_type || 'HAND').toUpperCase() === gradeType &&
      String(it.category || 'REGULAR').toUpperCase() === category &&
      Number(it.film_width_mm) === width &&
      (it.core_size_mm ?? null) === (core ?? null))
    if (dup) {
      setFormError(`An active tare already exists for ${gradeType}/${category}/${width}mm/core ${core ?? 'legacy'}. Edit that setting instead.`)
      return
    }
    try {
      const body = {
        grade_type: gradeType, category, film_width_mm: width,
        size: form.size.trim(), core_size_mm: core, tare_weight: tw,
        uom: form.uom || 'kg', notes: form.notes || '', is_active: isActive,
      }
      const res = form.id
        ? await api.patch(`/production/settings/tare-weights/${form.id}`, body)
        : await api.post('/production/settings/tare-weights', body)
      // The backend reports how many existing PENDING records may now match.
      // Detection is read-only: nothing is recalculated on save.
      const count = Number(res.data?.pending_recalc_count || 0)
      setNotice(count > 0 ? { settingId: res.data?.id || form.id, count } : null)
      setRecalcResult(null)
      setShowForm(false); setForm({})
      load()
    } catch (e) {
      setFormError(e.response?.data?.detail || e.message)
    }
  }

  const openPreview = async (settingId) => {
    if (previewBusy) return
    setPreviewBusy(true); setPreviewError('')
    try {
      const res = await api.get('/production/records/recalculation-preview', {
        params: settingId ? { setting_id: settingId } : {},
      })
      setPreview(res.data || {})
      setSelected(approvableIds(res.data))
      setDetailRow(null)
      setShowPreview(true)
    } catch (e) {
      setPreviewError(e.response?.data?.detail || e.message)
    } finally {
      setPreviewBusy(false)
    }
  }

  const toggleSelected = (id, checked) => {
    setSelected((list) => checked ? [...list, id] : list.filter((x) => x !== id))
  }

  const approve = async () => {
    if (!preview || selected.length === 0 || approveBusy) return
    setApproveBusy(true); setPreviewError('')
    try {
      const res = await api.post('/production/records/approve-recalculation',
        approvalBody(preview, selected))
      setRecalcResult(res.data || {})
      setShowPreview(false); setPreview(null); setSelected([])
      setDetailRow(null); setNotice(null)
      load()
      // Refresh the Production Records tab after successful processing.
      window.dispatchEvent(new Event('kalika:production-records-refresh'))
    } catch (e) {
      setPreviewError(e.response?.data?.detail || e.message)
    } finally {
      setApproveBusy(false)
    }
  }

  const remove = (r) => {
    const key = `size "${r.size}"${r.core_size_mm ? ` / core ${r.core_size_mm} mm` : ''}`
    if (!window.confirm(`Delete tare weight setting for ${key}? Existing production records keep their stored tare value.`)) return
    api.delete(`/production/settings/tare-weights/${r.id}`)
      .then(() => load())
      .catch((e) => alert('Delete failed: ' + (e.response?.data?.detail || e.message)))
  }

  const cols = [
    { key: 'grade_type', label: 'Grade Type', render: (r) => <span className="font-medium">{labelOf(r.grade_type)}</span> },
    { key: 'category', label: 'Category', render: (r) => <Badge className="bg-slate-100 text-slate-600">{labelOf(r.category)}</Badge> },
    { key: 'film_width_mm', label: 'Film Width', render: (r) => <span className="tabular-nums">{r.film_width_mm ? `${fmtNum(r.film_width_mm)} mm` : '—'}</span> },
    { key: 'size', label: 'Film Size', render: (r) => <span className="font-medium">{r.size}</span> },
    { key: 'core_size_mm', label: 'Core Size', render: (r) => <span className={r.core_size_mm ? 'font-medium' : 'text-slate-400'}>{r.core_size_mm ? `${r.core_size_mm} mm` : '—'}</span> },
    { key: 'tare_weight', label: 'Tare Weight', render: (r) => <span className="font-semibold tabular-nums">{fmtNum(r.tare_weight)} {r.uom}</span> },
    { key: 'is_active', label: 'Status', render: (r) => <Badge className={r.is_active ? 'bg-green-100 text-green-700' : 'bg-slate-100 text-slate-500'} dot>{r.is_active ? 'Active' : 'Inactive'}</Badge> },
    { key: 'notes', label: 'Notes', render: (r) => <span className="text-slate-500 text-xs">{r.notes || '—'}</span> },
    { key: 'updated_by', label: 'Updated By', render: (r) => <span className="text-xs text-slate-500">{r.updated_by || '—'}</span> },
    ...(canManage ? [{ key: 'actions', label: '', render: (r) => (
      <div className="flex items-center gap-0.5">
        <button onClick={() => { setForm({ id: r.id, grade_type: r.grade_type || 'HAND', category: r.category || 'REGULAR', film_width_mm: r.film_width_mm ?? '', size: r.size, core_size_mm: r.core_size_mm ?? '', tare_weight: r.tare_weight, uom: r.uom, notes: r.notes, is_active: r.is_active !== false }); setFormError(''); setShowForm(true) }} className="text-slate-400 hover:text-slate-700 p-1 hover:bg-gray-100 rounded" title="Edit"><Pencil size={15} /></button>
        <button onClick={() => remove(r)} className="text-slate-400 hover:text-red-600 p-1 hover:bg-red-50 rounded" title="Delete"><Trash2 size={14} /></button>
      </div>
    )}] : []),
  ]

  const statusClass = (r) => r.status === 'ELIGIBLE'
    ? 'bg-green-100 text-green-700'
    : r.status === 'MANUAL_REVIEW' ? 'bg-amber-100 text-amber-700' : 'bg-slate-100 text-slate-500'
  const previewCols = [
    { key: '_select', label: '', render: (r) => isApprovable(r)
      ? <input type="checkbox" className="accent-amber-500" checked={selected.includes(r.record_id)}
          onClick={(e) => e.stopPropagation()}
          onChange={(e) => toggleSelected(r.record_id, e.target.checked)} aria-label={`Select record ${r.record_id}`} />
      : <span className="text-slate-300">—</span> },
    { key: 'record_id', label: 'Record ID', render: (r) => <span className="font-semibold tabular-nums">{r.record_id}</span> },
    { key: 'batch_number', label: 'Batch Number', render: (r) => <span className="text-xs">{r.batch_number || '—'}</span> },
    { key: 'production_date', label: 'Production Date', render: (r) => <span className="tabular-nums text-xs">{r.production_date || '—'}</span> },
    { key: 'product', label: 'Product', render: (r) => <span className="text-xs">{r.product || '—'}</span> },
    { key: 'size', label: 'Size', render: (r) => <span className="tabular-nums">{r.size || '—'}</span> },
    { key: 'core', label: 'Core', render: (r) => <span className="tabular-nums">{r.core ? `${fmtNum(r.core)} mm` : '—'}</span> },
    { key: 'original_grade', label: 'Original Grade', render: (r) => <span className="text-xs">{r.original_grade || '—'}</span> },
    { key: 'normalized_grade', label: 'Normalized Grade', render: (r) => <span className="text-xs">{r.normalized_grade || '—'}</span> },
    { key: 'category', label: 'Category', render: (r) => <span className="text-xs">{labelOf(r.category)}</span> },
    { key: 'gross_weight', label: 'Gross Weight', render: (r) => <span className="tabular-nums">{fmtWt(r.gross_weight)}</span> },
    { key: 'proposed_tare', label: 'Proposed Tare', render: (r) => <span className="tabular-nums">{fmtKg(r.proposed_tare)}</span> },
    { key: 'expected_net_weight', label: 'Expected Net', render: (r) => <span className="font-semibold text-green-700 tabular-nums">{fmtKg(r.expected_net_weight)}</span> },
    { key: 'tare_setting_id', label: 'Tare Setting ID', render: (r) => <span className="tabular-nums">{r.tare_setting_id ?? '—'}</span> },
    { key: 'status_label', label: 'Status', render: (r) => <Badge className={statusClass(r)} dot>{r.status_label || '—'}</Badge> },
    { key: 'reason', label: 'Reason', render: (r) => <span className="text-xs text-slate-500">{r.reason || '—'}</span> },
  ]

  const ps = previewSummary(preview)
  const rs = resultSummary(recalcResult)

  return (
    <div className="space-y-4">
      <div className="rounded-lg bg-blue-50 border border-blue-200 text-blue-800 px-4 py-2.5 text-sm flex items-start gap-2">
        <Info size={16} className="mt-0.5 shrink-0" />
        <span>
          Configure the Less/Tare Weight for each <b>Grade Type + Category + Film Width + Core Size</b> combination (S = 6 mm, M = 8 mm, L = 10 mm, XL = 12 mm). When a weighing transaction arrives, the ERP looks up these keys and calculates
          <b> Net Weight = Gross Weight − Tare Weight</b>. Printing (PRK) uses the Regular Hand Grade setting — no separate PRK value. The applied tare is stored on every production record, so changing these values never alters historical records. A missing match is flagged <b>Tare Missing</b> — no zero or other value is substituted.
        </span>
      </div>

      {notice && notice.count > 0 && (
        <div className="rounded-lg bg-amber-50 border border-amber-200 text-amber-800 px-4 py-2.5 text-sm flex items-start gap-2 flex-wrap">
          <AlertTriangle size={16} className="mt-0.5 shrink-0" />
          <span className="flex-1">
            <b>{fmtNum(notice.count)}</b> existing PENDING record(s) may now match this Tare Setting.
            Nothing has been recalculated — preview the records and approve explicitly.
          </span>
          <button onClick={() => openPreview(notice.settingId)} disabled={previewBusy}
            className="btn btn-secondary btn-sm">
            <RefreshCw size={14} /> {previewBusy ? 'Checking…' : 'Preview Pending Records'}
          </button>
        </div>
      )}

      {previewError && (
        <div className="rounded-lg bg-red-50 border border-red-200 text-red-700 px-4 py-2.5 text-xs">{previewError}</div>
      )}

      {recalcResult && (
        <div className="rounded-lg bg-green-50 border border-green-200 text-green-800 px-4 py-3 text-xs">
          <div className="font-semibold mb-1.5 flex items-center gap-1.5"><CheckCircle2 size={14} /> Processing results</div>
          <div className="flex flex-wrap gap-x-5 gap-y-1 tabular-nums">
            <span>Total processed: <b>{fmtNum(rs.processed)}</b></span>
            <span>Successfully recalculated: <b>{fmtNum(rs.success)}</b></span>
            <span>Failed: <b>{fmtNum(rs.failed)}</b></span>
            <span>Skipped: <b>{fmtNum(rs.skipped)}</b></span>
            <span>Manual review required: <b>{fmtNum(rs.manualReview)}</b></span>
          </div>
          {failureRows(recalcResult).length > 0 && (
            <div className="mt-2 text-red-700">
              {failureRows(recalcResult).map((r) => (
                <div key={r.record_id}>Record #{r.record_id} — {r.result.toLowerCase()}: {r.reason || 'no reason reported'}</div>
              ))}
            </div>
          )}
        </div>
      )}

      <Card title="Tare Weight Settings" subtitle="One tare weight per Film Size + Core Size — used for Net Weight calculation"
        actions={canManage ? <div className="flex items-center gap-2 flex-wrap">
          <button onClick={() => openPreview(null)} disabled={previewBusy} className="btn btn-secondary">
            <RefreshCw size={15} /> {previewBusy ? 'Checking…' : 'Preview Pending Records'}
          </button>
          <button onClick={() => { setForm({ uom: 'kg', core_size_mm: '', film_width_mm: '', grade_type: 'HAND', category: 'REGULAR', is_active: true }); setFormError(''); setShowForm(true) }} className="btn btn-primary"><Plus size={15} /> Add Tare Weight</button>
        </div> : null}>
        {loading ? <Loading /> : items.length === 0
          ? <Empty text="No tare weights configured yet — records received for unconfigured sizes are flagged as Tare Missing" />
          : <Table columns={cols} data={items} keyField="id" />}
      </Card>

      <Modal open={showForm} title={form.id ? 'Edit Tare Weight' : 'Add Tare Weight'} subtitle="Sample only — enter the actual values provided by production"
        onClose={() => setShowForm(false)}
        footer={<>
          <button onClick={() => setShowForm(false)} className="btn btn-secondary">Cancel</button>
          <button onClick={save} className="btn btn-primary">Save</button>
        </>}>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-sm">
          {formError && <div className="sm:col-span-2 rounded-lg bg-red-50 border border-red-200 text-red-700 px-3 py-2 text-xs">{formError}</div>}
          <div><label className="block text-slate-500 text-xs mb-1">Grade Type</label>
            <select value={form.grade_type || 'HAND'} onChange={(e) => setForm({ ...form, grade_type: e.target.value })} className="input w-full">
              {MANUAL_GRADE_TYPES.map((o) => <option key={o} value={o}>{labelOf(o)}</option>)}
            </select></div>
          <div><label className="block text-slate-500 text-xs mb-1">Category</label>
            <select value={form.category || 'REGULAR'} onChange={(e) => setForm({ ...form, category: e.target.value })} className="input w-full">
              {CATEGORY_OPTIONS.map((o) => <option key={o} value={o} disabled={o === 'PRINTING'}>{o === 'PRINTING' ? 'Printing (uses Regular)' : labelOf(o)}</option>)}
            </select>
            <p className="text-amber-600 text-[11px] mt-1">PRK uses Regular Hand Grade tare; do not create a duplicate PRK setting. Printing is rejected by the backend.</p></div>
          <div><label className="block text-slate-500 text-xs mb-1">Film Width (mm)</label>
            <input type="number" min="1" step="1" value={form.film_width_mm ?? ''} onChange={(e) => setForm({ ...form, film_width_mm: e.target.value })} className="input" placeholder="e.g. 500 — derived from Film Size if blank" /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Film Size (original sticker text) <span className="text-red-500">*</span></label>
            <input value={form.size || ''} onChange={(e) => setForm({ ...form, size: e.target.value })} className="input" placeholder="e.g. 500 PRK" /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Core Size (mm)</label>
            <input type="number" min="1" step="1" value={form.core_size_mm ?? ''} onChange={(e) => setForm({ ...form, core_size_mm: e.target.value })} className="input" placeholder="6 / 10 / 12 — leave blank for legacy settings" /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Tare Weight (kg) <span className="text-red-500">*</span></label>
            <input type="number" min="0" step="0.001" value={form.tare_weight ?? ''} onChange={(e) => setForm({ ...form, tare_weight: e.target.value })} className="input" placeholder="e.g. 5" /></div>
          <div><label className="block text-slate-500 text-xs mb-1">UOM</label>
            <input value={form.uom || 'kg'} onChange={(e) => setForm({ ...form, uom: e.target.value })} className="input" /></div>
          <div><label className="block text-slate-500 text-xs mb-1">Status</label>
            <select value={form.is_active === false ? 'inactive' : 'active'} onChange={(e) => setForm({ ...form, is_active: e.target.value === 'active' })} className="input w-full">
              <option value="active">Active</option>
              <option value="inactive">Inactive</option>
            </select></div>
          <div className="sm:col-span-2"><label className="block text-slate-500 text-xs mb-1">Notes</label>
            <textarea value={form.notes || ''} onChange={(e) => setForm({ ...form, notes: e.target.value })} className="input" rows={2} /></div>
          <div className="sm:col-span-2 text-[11px] text-slate-400">Duplicate effective settings (same Grade Type / Category / Film Width / Core Size) are not allowed.</div>
        </div>
      </Modal>

      <Modal open={showPreview} xwide
        title="Preview Pending Records"
        subtitle="Read-only check — no record or inventory changes until you approve"
        onClose={() => { setShowPreview(false); setDetailRow(null) }}
        footer={<>
          <button onClick={() => { setShowPreview(false); setDetailRow(null); setPreview(null); setSelected([]) }} className="btn btn-secondary">Cancel</button>
          <button onClick={approve} disabled={approveBusy || selected.length === 0} className="btn btn-primary">
            {approveBusy ? 'Processing…' : `Approve & Recalculate (${selected.length})`}
          </button>
        </>}>
        {previewError && <div className="rounded-lg bg-red-50 border border-red-200 text-red-700 px-3 py-2 text-xs mb-3">{previewError}</div>}
        <div className="rounded-lg bg-slate-50 border border-slate-200 px-4 py-2.5 text-xs text-slate-700 mb-3 flex flex-wrap gap-x-5 gap-y-1 tabular-nums">
          <span>Total checked: <b>{fmtNum(ps.totalChecked)}</b></span>
          <span>Eligible: <b>{fmtNum(ps.eligible)}</b></span>
          <span>Manual review: <b>{fmtNum(ps.manualReview)}</b></span>
          <span>Excluded: <b>{fmtNum(ps.excluded)}</b></span>
          <span>Total expected net weight: <b>{fmtWt(ps.totalExpectedNet)}</b></span>
        </div>
        <p className="text-[11px] text-slate-500 mb-2">
          Only <b>Eligible</b> rows can be selected. Click any row to inspect its original machine payload.
          Preview is read-only; recalculation happens only after <b>Approve &amp; Recalculate</b>.
        </p>
        <Table columns={previewCols} data={preview?.rows || []} keyField="record_id" dense
          onRowClick={(r) => setDetailRow(r)}
          empty={<Empty text="No PENDING Tare Missing records to check" />} />
        {preview?.note && <div className="mt-2 text-xs text-amber-700">Note: {preview.note}</div>}
      </Modal>

      <Modal open={!!detailRow} title={`Record #${detailRow?.record_id ?? ''}`}
        subtitle="Original machine data — preserved unchanged during recalculation"
        onClose={() => setDetailRow(null)}
        footer={<button onClick={() => setDetailRow(null)} className="btn btn-secondary">Close</button>}>
        {detailRow && (
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4 text-sm">
            <DetailField label="Batch Number" value={detailRow.batch_number} />
            <DetailField label="Production Date" value={detailRow.production_date} />
            <DetailField label="Product" value={detailRow.product} />
            <DetailField label="Size / Core" value={`${detailRow.size || '—'} / ${detailRow.core ?? '—'} mm`} />
            <DetailField label="Original Grade" value={detailRow.original_grade} />
            <DetailField label="Normalized Grade" value={detailRow.normalized_grade} />
            <DetailField label="Category" value={detailRow.category} />
            <DetailField label="Gross Weight" value={fmtWt(detailRow.gross_weight)} />
            <DetailField label="Proposed Tare" value={fmtKg(detailRow.proposed_tare)} />
            <DetailField label="Expected Net Weight" value={fmtKg(detailRow.expected_net_weight)} />
            <DetailField label="Tare Setting ID" value={detailRow.tare_setting_id} />
            <DetailField label="Status" value={detailRow.status_label} />
            <DetailField label="Reason" value={detailRow.reason} span />
            <DetailField label="Original machine payload" span>
              <pre className="text-[11px] whitespace-pre-wrap break-words bg-slate-50 border border-slate-200 rounded p-2">{detailRow.raw_payload || '—'}</pre>
            </DetailField>
          </div>
        )}
      </Modal>
    </div>
  )
}

// ---------------------------------------------------------------------------
// 4. Machine Integration (preparation only)
// ---------------------------------------------------------------------------
const CONFIG_FIELD_LABELS = {
  com_port: 'COM Port', baud_rate: 'Baud Rate', data_bits: 'Data Bits',
  parity: 'Parity', stop_bits: 'Stop Bits', ip_address: 'IP Address',
  tcp_port: 'TCP Port', api_endpoint: 'API Endpoint', api_key_ref: 'API Key Reference',
  poll_interval_seconds: 'Poll Interval (seconds)',
}

export function MachineIntegrationTab() {
  const { user } = useAuth()
  const canManage = ['admin', 'manager'].includes(user?.role)
  const canWrite = user?.role && user.role !== 'viewer'

  const [status, setStatus] = useState(null)
  const [txns, setTxns] = useState([])
  const [txnTotal, setTxnTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [config, setConfig] = useState(null)
  const [configMsg, setConfigMsg] = useState('')
  const [simBusy, setSimBusy] = useState(false)
  const [simResult, setSimResult] = useState(null)
  const [receiverBusy, setReceiverBusy] = useState(false)
  const [receiverMsg, setReceiverMsg] = useState('')
  const [failedTxns, setFailedTxns] = useState([])
  const [retryPreview, setRetryPreview] = useState(null)
  const [retryBusy, setRetryBusy] = useState(false)
  const [retryError, setRetryError] = useState('')

  // Status-only poll keeps the receiver card live without reloading the inbox.
  const loadStatus = useCallback(() => api.get('/production/machine/status')
    .then((s) => {
      setStatus(s.data)
      const c = s.data?.connection
      if (c) {
        setConfig((prev) => prev && prev._dirty ? prev
          : { name: c.name, connection_type: c.connection_type, config: c.config || {}, notes: c.notes || '' })
      }
    })
    .catch(() => setStatus(null)), [])

  const load = useCallback(() => {
    setLoading(true)
    return Promise.all([
      loadStatus(),
      api.get('/production/machine/transactions', { params: { page_size: 10 } }),
      api.get('/production/machine/transactions', { params: { status: 'FAILED', page_size: 500 } }),
    ])
      .then(([, t, f]) => {
        setTxns(t.data.items || [])
        setTxnTotal(t.data.total || 0)
        setFailedTxns((f.data.items || []).filter((r) => r.status === 'FAILED'))
      })
      .catch(() => { setTxns([]); setTxnTotal(0); setFailedTxns([]) })
      .finally(() => setLoading(false))
  }, [loadStatus])

  useEffect(() => {
    load()
    const timer = setInterval(loadStatus, 5000)
    return () => clearInterval(timer)
  }, [load, loadStatus])

  const saveConfig = async () => {
    setConfigMsg('')
    try {
      const payload = { name: config.name, connection_type: config.connection_type, config: config.config || {}, notes: config.notes || '' }
      await api.put('/production/machine/config', payload)
      setConfig({ ...payload, _dirty: false })
      setConfigMsg('Configuration saved. For TCP-IP, start the receiver below — saving the config does not open the listener.')
      load()
    } catch (e) {
      setConfigMsg(e.response?.data?.detail || e.message)
    }
  }

  const controlReceiver = async (action) => {
    setReceiverBusy(true)
    setReceiverMsg('')
    try {
      const r = await api.post(`/production/machine/receiver/${action}`)
      setReceiverMsg(`${action === 'start' ? 'Receiver started' : 'Receiver stopped'} on ${r.data.host}:${r.data.port}`)
      await loadStatus()
    } catch (e) {
      setReceiverMsg(e.response?.data?.detail || e.message)
    } finally {
      setReceiverBusy(false)
    }
  }

  const runSimulation = async () => {
    setSimBusy(true)
    setSimResult(null)
    try {
      const r = await api.post('/production/machine/simulate')
      setSimResult(r.data)
      load()
    } catch (e) {
      setSimResult({ status: 'FAILED', error: e.response?.data?.detail || e.message })
    } finally {
      setSimBusy(false)
    }
  }

  // Dry-run only — the retry-failed endpoint is never called with dry_run=false.
  const previewRetry = async () => {
    setRetryBusy(true)
    setRetryError('')
    setRetryPreview(null)
    try {
      const r = await api.post('/production/machine/transactions/retry-failed', null, { params: { dry_run: true } })
      setRetryPreview(r.data || {})
    } catch (e) {
      setRetryError(e.response?.data?.detail || e.message)
    } finally {
      setRetryBusy(false)
    }
  }

  const conn = status?.connection
  const counters = status?.counters || {}
  const receiver = status?.receiver || null
  const bridge = status?.bridge || null
  const toIst = (v) => (v ? new Date(v).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', hour12: true }) : '—')
  const OFFICE_PC_IP = '192.168.0.201'
  const BRIDGE_BADGE = {
    connected: 'bg-green-100 text-green-700',
    disconnected: 'bg-red-100 text-red-600',
    unknown: 'bg-slate-100 text-slate-600',
  }
  const LISTENER_BADGE = {
    listening: 'bg-green-100 text-green-700',
    not_listening: 'bg-red-100 text-red-600',
    unknown: 'bg-slate-100 text-slate-600',
  }
  const CONVERTER_LABEL = {
    connected: 'Converter Connected',
    disconnected: 'Bridge Online – Converter Disconnected',
    unknown: 'Unknown (bridge stale)',
  }
  const receiverCounters = receiver?.counters || {}
  const placeholders = conn?.config_placeholders || []

  const txnCols = [
    { key: 'weighing_date', label: 'Weighing Date (IST)', render: (r) => <span className="text-xs tabular-nums">{weighDate(r)}</span> },
    { key: 'weighing_time', label: 'Weighing Time (IST)', render: (r) => <span className="text-xs tabular-nums">{weighTime(r)}</span> },
    { key: 'received_at', label: 'Received', render: (r) => <span className="text-xs tabular-nums">{r.received_at ? new Date(r.received_at).toLocaleString() : '—'}</span> },
    { key: 'transaction_uid', label: 'Transaction ID', render: (r) => <span className="font-mono text-xs">{r.transaction_uid}</span> },
    { key: 'source', label: 'Source', render: (r) => <span className="text-xs">{r.source === 'SIMULATION' ? 'Simulation' : r.source === 'MANUAL' ? 'Manual' : 'Machine'}</span> },
    { key: 'box_number', label: 'Box', render: (r) => r.box_number || '—' },
    { key: 'status', label: 'Status', render: (r) => <Badge className={TXN_CLASS[r.status] || 'bg-slate-100 text-slate-600'} dot>{r.status}</Badge> },
    { key: 'error_message', label: 'Error / Note', render: (r) => <span className="text-xs text-slate-500">{r.error_message || (r.duplicate_count ? `Repeated ${r.duplicate_count}×` : '—')}</span> },
  ]

  const failedCols = [
    { key: 'id', label: 'ID', render: (r) => <span className="tabular-nums text-xs">{r.id ?? '—'}</span> },
    { key: 'transaction_uid', label: 'UID', render: (r) => <span className="font-mono text-xs">{r.transaction_uid || '—'}</span> },
    { key: 'box_number', label: 'Box', render: (r) => r.box_number || '—' },
    { key: 'status', label: 'Status', render: (r) => <Badge className={TXN_CLASS[r.status] || 'bg-red-100 text-red-600'} dot>{r.status || '—'}</Badge> },
    { key: 'error_message', label: 'Error', render: (r) => <span className="text-xs text-slate-500 max-w-[16rem] truncate block" title={r.error_message || ''}>{r.error_message || '—'}</span> },
    { key: '_hint', label: 'Classification', render: (r) => <span className="text-xs text-slate-600">{friendlyFailure(r.error_message)}</span> },
  ]

  const previewSummary = retryPreview ? Object.entries(retryPreview)
    .filter(([, v]) => v !== null && typeof v !== 'object')
    .map(([k, v]) => ({ label: k.replace(/_/g, ' '), value: String(v) })) : []
  const previewLists = retryPreview ? Object.entries(retryPreview)
    .filter(([, v]) => Array.isArray(v))
    .map(([k, v]) => ({ label: k.replace(/_/g, ' '), value: `${v.length} item(s)` })) : []

  return (
    <div className="space-y-4">
      <div className="rounded-lg bg-blue-50 border border-blue-200 text-blue-800 px-4 py-2.5 text-sm flex items-start gap-2">
        <Info size={16} className="mt-0.5 shrink-0" />
        <span>{status?.integration_note || 'Preparation only — the weighing machine keeps working independently (data entry, weighing, printing). The ERP only receives the weighing transactions.'}</span>
      </div>

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <StatCard label="Received Today" value={counters.received_today ?? '—'} icon={PlugZap} iconClass="bg-blue-50 text-blue-600" />
        <StatCard label="Processed" value={counters.processed ?? '—'} icon={CheckCircle2} iconClass="bg-green-50 text-green-600" />
        <StatCard label="Duplicates" value={counters.duplicate ?? '—'} icon={RotateCcw} iconClass="bg-amber-50 text-amber-600" />
        <StatCard label="Failed" value={counters.failed ?? '—'} icon={AlertTriangle} iconClass="bg-red-50 text-red-600" valueClass={counters.failed ? 'text-red-600' : ''} />
      </div>

      {/* Standalone office-PC Windows Bridge — PRIMARY production path. */}
      <Card
        title="Standalone Weighing Bridge Status"
        subtitle="Production path — office-PC Windows Bridge (separate from the optional internal TCP receiver below)"
        actions={
          <button onClick={loadStatus} className="btn btn-secondary">
            <RefreshCw size={14} /> Refresh
          </button>
        }
      >
        {!bridge ? (
          <div className="text-sm text-slate-500">No heartbeat received yet.</div>
        ) : bridge.available === false ? (
          <div className="rounded-lg bg-amber-50 border border-amber-200 text-amber-800 px-3 py-2 text-sm">
            No heartbeat received yet. Start the Windows Bridge service on the office PC.
          </div>
        ) : (
          <div className="space-y-3">
            {bridge.stale && (
              <div className="rounded-lg bg-red-50 border border-red-200 text-red-700 px-3 py-2 text-sm">
                <b>Disconnected / Stale</b> — last seen {toIst(bridge.last_heartbeat_at)}
                {bridge.bridge_version ? ` (v${bridge.bridge_version})` : ''}. Showing last known data only.
              </div>
            )}

            <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
              <div className="rounded-lg border border-slate-200 p-3">
                <div className="text-xs text-slate-500 mb-1">Windows Bridge</div>
                <Badge className={BRIDGE_BADGE[bridge.bridge_state] || BRIDGE_BADGE.unknown} dot>
                  {bridge.bridge_state === 'connected' ? 'Connected' : 'Disconnected'}
                </Badge>
              </div>
              <div className="rounded-lg border border-slate-200 p-3">
                <div className="text-xs text-slate-500 mb-1">Converter</div>
                <Badge className={BRIDGE_BADGE[bridge.converter_state === 'connected' ? 'connected' : bridge.converter_state === 'unknown' ? 'unknown' : 'disconnected']} dot>
                  {CONVERTER_LABEL[bridge.converter_state] || 'Unknown'}
                </Badge>
              </div>
              <div className="rounded-lg border border-slate-200 p-3">
                <div className="text-xs text-slate-500 mb-1">TCP Listener</div>
                <Badge className={LISTENER_BADGE[bridge.tcp_listener_state] || LISTENER_BADGE.unknown} dot>
                  {bridge.tcp_listener_state === 'listening' ? 'Listening' : bridge.tcp_listener_state === 'not_listening' ? 'Not Listening' : 'Unknown'}
                </Badge>
              </div>
              <div className="rounded-lg border border-slate-200 p-3">
                <div className="text-xs text-slate-500 mb-1">Bridge ID</div>
                <div className="font-medium text-sm">{bridge.bridge_id || '—'}</div>
              </div>
            </div>

            <div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-xs">
              <div><span className="text-slate-500 block">Bridge Version</span><span className="font-medium">{bridge.bridge_version || '—'}</span></div>
              <div><span className="text-slate-500 block">Office PC IP</span><span className="font-medium">{OFFICE_PC_IP}</span></div>
              <div><span className="text-slate-500 block">Converter IP</span><span className="font-medium">{bridge.converter_ip || '—'}</span></div>
              <div><span className="text-slate-500 block">TCP Port</span><span className="font-medium">{bridge.tcp_port ?? '—'}</span></div>
              <div><span className="text-slate-500 block">Last Heartbeat</span><span className="font-medium">{toIst(bridge.last_heartbeat_at)}</span></div>
              <div><span className="text-slate-500 block">Last Frame Received</span><span className="font-medium">{toIst(bridge.last_frame_received_at)}</span></div>
              <div><span className="text-slate-500 block">Last Weight Received</span><span className="font-medium">{toIst(bridge.last_weight_received_at)}</span></div>
              <div><span className="text-slate-500 block">Last ERP Sync</span><span className="font-medium">{toIst(bridge.last_erp_sync_at)}</span></div>
            </div>

            <div className="grid grid-cols-2 md:grid-cols-5 gap-2 text-xs border-t border-slate-100 pt-3">
              <div><span className="text-slate-500 block">Pending Queue</span><b>{bridge.queue?.pending ?? 0}</b></div>
              <div><span className="text-slate-500 block">In Flight</span><b>{bridge.queue?.in_flight ?? 0}</b></div>
              <div><span className="text-slate-500 block">Failed</span><b className="text-red-600">{bridge.queue?.failed ?? 0}</b></div>
              <div><span className="text-slate-500 block">Review</span><b>{bridge.queue?.review ?? 0}</b></div>
              <div><span className="text-slate-500 block">Total</span><b>{bridge.queue?.total ?? 0}</b></div>
            </div>

            {bridge.connected_client_ips?.length > 0 && (
              <div className="text-xs text-slate-500">
                Connected clients: <span className="font-mono">{bridge.connected_client_ips.join(', ')}</span>
              </div>
            )}

            {bridge.age_seconds != null && (
              <div className="text-xs text-slate-400">Heartbeat age: {bridge.age_seconds}s (stale after 90s)</div>
            )}
          </div>
        )}
      </Card>

      {receiver && (
        <Card
          title="TCP Receiver (Galaxy BS44)"
          subtitle="Optional internal ERP listener — not used by the standalone Bridge integration above."
          actions={canManage ? (
            <div className="flex items-center gap-2">
              {receiver.running ? (
                <button onClick={() => controlReceiver('stop')} disabled={receiverBusy} className="btn btn-secondary">
                  <Square size={14} /> {receiverBusy ? 'Working…' : 'Stop Listener'}
                </button>
              ) : (
                <button onClick={() => controlReceiver('start')} disabled={receiverBusy || conn?.connection_type !== 'TCP_IP'}
                  title={conn?.connection_type !== 'TCP_IP' ? 'Save connection type as TCP_IP first' : ''}
                  className="btn btn-primary">
                  <Play size={14} /> {receiverBusy ? 'Working…' : 'Start Listener'}
                </button>
              )}
            </div>
          ) : <span className="text-xs text-slate-400">Manager/Admin only</span>}
        >
          <div className="space-y-3 text-sm">
            <div className="flex items-center justify-between">
              <div>
                <div className="font-semibold text-slate-800 font-mono">{receiver.host}:{receiver.port}</div>
                <div className="text-xs text-slate-500">Encoding {receiver.encoding} · Max frame {receiver.max_frame_bytes} bytes</div>
              </div>
              <Badge className={RECEIVER_CLASS[receiver.running ? 'running' : 'stopped']} dot>
                {receiver.running ? 'Listening' : 'Stopped'}
              </Badge>
            </div>

            <div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-xs">
              <div><span className="text-slate-500 block">Active clients</span><span className="font-medium">{receiver.active_connections ?? '—'}</span></div>
              <div><span className="text-slate-500 block">Last peer</span><span className="font-medium">{receiver.last_peer || '—'}</span></div>
              <div><span className="text-slate-500 block">Last activity</span><span className="font-medium">{receiver.last_activity_at ? new Date(receiver.last_activity_at).toLocaleString() : '—'}</span></div>
              <div><span className="text-slate-500 block">Raw log</span><span className="font-medium truncate" title={receiver.raw_log_path || 'Not configured'}>{receiver.raw_log_path || 'Not configured'}</span></div>
            </div>

            <div className="grid grid-cols-3 md:grid-cols-6 gap-2 text-xs border-t border-slate-100 pt-3">
              <div><span className="text-slate-500 block">Chunks</span><b>{receiverCounters.chunks_received ?? 0}</b></div>
              <div><span className="text-slate-500 block">Frames</span><b>{receiverCounters.frames_received ?? 0}</b></div>
              <div><span className="text-slate-500 block">Processed</span><b className="text-green-700">{receiverCounters.processed ?? 0}</b></div>
              <div><span className="text-slate-500 block">Duplicates</span><b className="text-amber-700">{receiverCounters.duplicates ?? 0}</b></div>
              <div><span className="text-slate-500 block">Failed</span><b className="text-red-600">{receiverCounters.failed ?? 0}</b></div>
              <div><span className="text-slate-500 block">Parse errors</span><b>{receiverCounters.parse_errors ?? 0}</b></div>
            </div>

            {receiver.last_error && (
              <div className="rounded-lg bg-red-50 border border-red-200 text-red-700 px-3 py-2 text-xs">
                <b>Last error:</b> {receiver.last_error}
              </div>
            )}

            {receiver.recent_events?.length > 0 && (
              <div className="border rounded-lg p-3 bg-slate-50">
                <div className="text-xs font-semibold text-slate-500 uppercase tracking-wide mb-2 flex items-center gap-1"><Radio size={13} /> Recent frames</div>
                <div className="space-y-1 font-mono text-[11px] text-slate-600">
                  {receiver.recent_events.slice(-4).reverse().map((event, i) => <div key={`${i}-${event}`}>{event}</div>)}
                </div>
              </div>
            )}

            {!receiver.running && conn?.connection_type !== 'TCP_IP' && (
              <div className="rounded-lg bg-amber-50 border border-amber-200 text-amber-800 px-3 py-2 text-xs">
                Save the connection type as <b>TCP_IP</b> to enable Start, or set <b>WEIGHING_TCP_ENABLED=true</b> at startup with a saved TCP_IP config.
              </div>
            )}

            {receiverMsg && (
              <div className="rounded-lg bg-slate-50 border border-slate-200 text-slate-600 px-3 py-2 text-xs">{receiverMsg}</div>
            )}
          </div>
        </Card>
      )}

      {loading ? <Loading /> : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {/* Connection status */}
          <Card title="Machine Connection" subtitle="Saved integration configuration and last activity">
            {conn ? (
              <div className="space-y-3 text-sm">
                <div className="flex items-center justify-between">
                  <div>
                    <div className="font-semibold text-slate-800">{conn.name}</div>
                    <div className="text-xs text-slate-500">Type: {conn.connection_type}</div>
                  </div>
                  <Badge className={CONN_CLASS[conn.status] || 'bg-slate-100 text-slate-600'} dot>{CONN_LABEL[conn.status] || conn.status}</Badge>
                </div>
                <div className="grid grid-cols-2 gap-2 text-xs">
                  <div><span className="text-slate-500 block">Last activity</span><span className="font-medium">{conn.last_seen_at ? new Date(conn.last_seen_at).toLocaleString() : '—'}</span></div>
                  <div><span className="text-slate-500 block">Last error</span><span className="font-medium text-red-600">{conn.last_error || '—'}</span></div>
                </div>
                {status?.last_transaction && (
                  <div className="border rounded-lg p-3 bg-slate-50">
                    <div className="text-xs font-semibold text-slate-500 uppercase tracking-wide mb-1">Last received transaction</div>
                    <div className="text-xs space-y-0.5">
                      <div><span className="text-slate-500">ID:</span> <span className="font-mono">{status.last_transaction.transaction_uid}</span></div>
                      <div><span className="text-slate-500">Box:</span> {status.last_transaction.box_number || '—'} · <span className="text-slate-500">Status:</span> {status.last_transaction.status}</div>
                      <div><span className="text-slate-500">Weighing Date/Time:</span> {weighDate(status.last_transaction)} {weighTime(status.last_transaction)} IST · <span className="text-slate-500">Received:</span> {new Date(status.last_transaction.received_at).toLocaleString()}</div>
                    </div>
                  </div>
                )}
                {status?.last_record && (
                  <div className="border rounded-lg p-3 bg-green-50/50">
                    <div className="text-xs font-semibold text-slate-500 uppercase tracking-wide mb-1">Last production record</div>
                    <div className="text-xs space-y-0.5">
                      <div><span className="font-medium">{status.last_record.product_name}</span> · Box {status.last_record.box_number} · {status.last_record.size}</div>
                      <div>Gross {fmtWt(status.last_record.gross_weight)} → Net <b className="text-green-700">{fmtWt(status.last_record.net_weight)}</b> · <SyncBadge status={status.last_record.inventory_sync_status} /></div>
                    </div>
                  </div>
                )}
              </div>
            ) : <Empty text="Connection status unavailable" />}
          </Card>

          {/* Configuration */}
          <Card title="Connection Configuration" subtitle="Placeholders only — filled in with the machine technician"
            actions={!canManage ? <span className="text-xs text-slate-400">Manager/Admin only</span> : null}>
            {config ? (
              <div className="space-y-3 text-sm">
                <div><label className="block text-slate-500 text-xs mb-1">Connection Name</label>
                  <input value={config.name || ''} disabled={!canManage} onChange={(e) => setConfig({ ...config, name: e.target.value, _dirty: true })} className="input disabled:bg-slate-50" /></div>
                <div><label className="block text-slate-500 text-xs mb-1">Connection Type</label>
                  <select value={config.connection_type || 'NONE'} disabled={!canManage}
                    onChange={(e) => setConfig({ ...config, connection_type: e.target.value, config: {}, _dirty: true })}
                    className="input disabled:bg-slate-50">
                    {(conn?.connection_types || []).map((t) => <option key={t} value={t}>{t === 'NONE' ? 'None (not configured)' : t === 'SIMULATION' ? 'Simulation (demo mode)' : t.replace('_', ' ')}</option>)}
                  </select></div>
                {placeholders.length > 0 && (
                  <div className="grid grid-cols-2 gap-2">
                    {placeholders.map((key) => (
                      <div key={key}>
                        <label className="block text-slate-500 text-xs mb-1">{CONFIG_FIELD_LABELS[key] || key}</label>
                        <input value={(config.config || {})[key] || ''} disabled={!canManage}
                          onChange={(e) => setConfig({ ...config, config: { ...(config.config || {}), [key]: e.target.value }, _dirty: true })}
                          className="input disabled:bg-slate-50" placeholder="Provided by technician" />
                      </div>
                    ))}
                  </div>
                )}
                <div><label className="block text-slate-500 text-xs mb-1">Notes</label>
                  <textarea value={config.notes || ''} disabled={!canManage} onChange={(e) => setConfig({ ...config, notes: e.target.value, _dirty: true })} className="input disabled:bg-slate-50" rows={2} placeholder="Machine model, protocol notes, technician contact…" /></div>
                {canManage && <button onClick={saveConfig} className="btn btn-primary"><Settings size={15} /> Save Configuration</button>}
                {configMsg && <div className="rounded-lg bg-slate-50 border border-slate-200 text-slate-600 px-3 py-2 text-xs">{configMsg}</div>}
              </div>
            ) : <Loading />}
          </Card>
        </div>
      )}

      {/* Simulation */}
      <Card title="Simulation Mode" subtitle="Demonstrates the ERP receiving workflow — clearly labelled, no real machine connected"
        actions={canWrite ? (
          <button onClick={runSimulation} disabled={simBusy} className="btn btn-secondary">
            <FlaskConical size={15} /> {simBusy ? 'Running…' : 'Simulate Weighing Transaction'}
          </button>
        ) : null}>
        <div className="text-sm text-slate-600 space-y-2">
          <p className="text-xs text-slate-500">
            Runs one sample packing-slip transaction (Product / Box No / Grade / Size / Micron / Date / Gross Weight / Barcode) through the real receiving pipeline:
            validation → duplicate check → tare lookup → Net Weight → production record → inventory sync. Configure a Tare Weight for size <b>400mm</b> first to see a complete sync.
          </p>
          {simResult && (
            <div className={`rounded-lg border px-3 py-2 text-xs ${simResult.status === 'PROCESSED' ? 'bg-green-50 border-green-200 text-green-700' : simResult.status === 'DUPLICATE' ? 'bg-amber-50 border-amber-200 text-amber-700' : 'bg-red-50 border-red-200 text-red-700'}`}>
              <b>SIMULATION — {simResult.status}</b>
              {simResult.record && <> · Box {simResult.record.box_number}, {simResult.record.product_name} {simResult.record.size}, Gross {fmtWt(simResult.record.gross_weight)}, Net {fmtWt(simResult.record.net_weight)}, Sync {simResult.record.inventory_sync_status}</>}
              {simResult.error && <> · {simResult.error}</>}
            </div>
          )}
        </div>
      </Card>

      {/* Integration inbox / error log */}
      <Card title="Received Transactions" subtitle={`Integration inbox and error log — ${txnTotal} transaction(s)`}
        actions={<button onClick={load} className="btn btn-secondary"><RefreshCw size={15} /> Refresh</button>}>
        {loading ? <Loading /> : txns.length === 0
          ? <Empty text="No transactions received yet — use Simulation Mode to demonstrate the workflow" />
          : <Table columns={txnCols} data={txns} keyField="id" dense />}
      </Card>

      {/* Failed transaction retry — preview only */}
      <Card title="Failed Transaction Retry" subtitle="Review failed weighing transactions and preview a retry (dry run)"
        actions={<button onClick={previewRetry} disabled={retryBusy} className="btn btn-secondary"><RotateCcw size={15} /> {retryBusy ? 'Previewing…' : 'Preview Retry'}</button>}>
        <div className="space-y-3">
          <div className="rounded-lg bg-amber-50 border border-amber-200 text-amber-800 px-3 py-2 text-xs flex items-start gap-2">
            <AlertTriangle size={14} className="mt-0.5 shrink-0" />
            <span>Preview is a <b>dry run</b> — no data is changed. An actual retry requires approval and is not triggered here.</span>
          </div>
          {loading ? <Loading /> : failedTxns.length === 0
            ? <Empty text="No failed transactions" />
            : <Table columns={failedCols} data={failedTxns} keyField="id" dense />}
          {retryError && <div className="rounded-lg bg-red-50 border border-red-200 text-red-700 px-3 py-2 text-xs">{retryError}</div>}
          {retryPreview && (
            <div className="rounded-lg bg-slate-50 border border-slate-200 p-3 text-xs">
              <div className="font-semibold text-slate-700 mb-2 flex items-center gap-1.5"><Info size={13} /> Retry preview (dry run — no changes applied)</div>
              {previewSummary.length === 0 && previewLists.length === 0
                ? <div className="text-slate-500">Preview returned no summary fields.</div>
                : (
                  <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
                    {[...previewSummary, ...previewLists].map((e, i) => (
                      <div key={`${e.label}-${i}`}><span className="text-slate-500 block capitalize">{e.label}</span><b className="tabular-nums">{e.value}</b></div>
                    ))}
                  </div>
                )}
            </div>
          )}
        </div>
      </Card>

      <div className="rounded-lg bg-slate-50 border border-slate-200 px-4 py-3 text-xs text-slate-600">
        <b>Live-mode checklist:</b> set the converter serial side to <b>9600 8-N-1</b>, flow control <b>None</b>, RFC2217 <b>off</b>; TCP Client → <b>192.168.0.201:8234</b>,
        PackLen <b>400</b>, Short Connection disabled, heartbeat None. The ERP host needs a static IP and firewall rule for <b>8234</b>.
        Verify the common Stretch Film product mapping (Product ID 412), then apply the prepared tare migration only after approval. Preview the 107-record recalculation and 16 failed retries as dry runs before any production change; never invent a tare for an unconfigured width/core pair.
      </div>
    </div>
  )
}
