// Return packaging-list rows in their printed serial order without mutating input.
export function sortPackagingLines(lines) {
  return [...(lines || [])].sort(
    (a, b) => (a.sr_no || 0) - (b.sr_no || 0) || (a.id || 0) - (b.id || 0)
  )
}

// Net WT = Gross WT - Less, kept at full float precision (no early rounding).
// Shared by the form and the scanner so both use the exact same calculation.
export const round6 = (n) => Number(Number(n || 0).toFixed(6))
export const calcNet = (gross, less) => round6((Number(gross) || 0) - (Number(less) || 0))

// ---- Direct barcode-to-Gross-Weight scanning -----------------------------
// The printed sticker barcode decodes directly to the gross weight itself,
// e.g. "31.700". No ProductionRecord lookup and no weighing/production DB
// query is involved: the decoded text IS the weight.

// Barcode wedge readers often append CR/LF or other control characters.
const WEIGHT_RE = /^\+?(?:\d+(?:\.\d+)?|\.\d+)$/

/**
 * Validate decoded barcode text and convert it into a positive numeric weight.
 * Returns { ok: true, value, text } or { ok: false, error }.
 */
export function parseScannedWeight(raw) {
  const text = String(raw ?? '').replace(/[\u0000-\u001F\u007F]/g, '').trim()
  if (!text) return { ok: false, error: 'Empty barcode — no weight read.' }
  if (!WEIGHT_RE.test(text)) {
    return { ok: false, error: `Invalid barcode "${text}" — expected a plain number like 31.700.` }
  }
  const value = Number(text)
  if (!Number.isFinite(value) || value <= 0) {
    return { ok: false, error: `"${text}" is not a positive weight.` }
  }
  return { ok: true, value, text }
}

// A barcode must leave the camera view (no decode for gapMs) before the same
// code can be accepted again. This suppresses repeated camera-frame reads of
// ONE visible sticker, but never rejects two intentional scans just because
// their weight values are identical — different boxes can weigh the same.
export const SCAN_GAP_MS = 1200

/**
 * Pure de-dup decision. `gate` is { code, lastSeen } or null.
 * - different code visible            -> accept
 * - same code still visible           -> reject (repeated frame)
 * - same code after a gap / re-arm    -> accept (intentional new scan)
 */
export function scanGateDecision(gate, text, now, gapMs = SCAN_GAP_MS) {
  const code = String(text ?? '')
  if (!gate || gate.code !== code || now - gate.lastSeen >= gapMs) {
    return { accept: true, gate: { code, lastSeen: now } }
  }
  return { accept: false, gate: { code, lastSeen: now } }
}

export function expireScanGate(gate, now, gapMs = SCAN_GAP_MS) {
  if (!gate || now - gate.lastSeen >= gapMs) return null
  return gate
}

export const rearmScanGate = () => null

/**
 * Add a scanned weight as gross_wt to the existing packaging-list lines.
 * Default Less is applied exactly once and Net WT uses the existing
 * Gross WT - Less formula. Existing rows and any manually edited Less are
 * preserved. The first completely empty gross row is filled, otherwise a new
 * row is appended; serial numbers are renumbered like the rest of the form.
 */
export function addScannedWeight(lines, gross, defaultLess) {
  const rows = (lines || []).map((l) => ({ ...l }))
  const value = Number(gross)
  const def = defaultLess === '' || defaultLess == null ? '' : String(defaultLess)
  const target = rows.findIndex((l) => l.gross_wt === '' || l.gross_wt == null)
  const base = target >= 0 ? rows[target] : null
  const lessTouched = !!(base && base.lessTouched)
  const less = lessTouched ? base.less : def
  const line = {
    ...(base || {}),
    gross_wt: String(value),
    less,
    net_wt: calcNet(value, less),
    lessTouched,
    source: 'scan',
  }
  if (target >= 0) rows[target] = line
  else rows.push(line)
  return rows.map((l, i) => ({ ...l, sr_no: i + 1 }))
}
