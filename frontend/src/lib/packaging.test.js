import test from 'node:test'
import assert from 'node:assert/strict'
import {
  sortPackagingLines, calcNet, parseScannedWeight, scanGateDecision,
  expireScanGate, rearmScanGate, addScannedWeight, SCAN_GAP_MS,
} from './packaging.js'

test('sortPackagingLines sorts rows by sr_no ascending without mutating input', () => {
  const lines = [
    { id: 30, sr_no: 24 },
    { id: 31, sr_no: 25 },
    { id: 32, sr_no: 26 },
    { id: 33, sr_no: 27 },
    { id: 34, sr_no: 28 },
    { id: 35, sr_no: 29 },
    { id: 1, sr_no: 1 },
    { id: 2, sr_no: 2 },
    { id: 3, sr_no: 3 },
  ]
  const sorted = sortPackagingLines(lines)

  assert.deepEqual(sorted.map((l) => l.sr_no), [1, 2, 3, 24, 25, 26, 27, 28, 29])
  assert.deepEqual(lines.map((l) => l.sr_no), [24, 25, 26, 27, 28, 29, 1, 2, 3])
})

test('sortPackagingLines handles missing rows and serials safely', () => {
  assert.deepEqual(sortPackagingLines(null), [])
  assert.deepEqual(sortPackagingLines([{ id: 2 }, { id: 1 }]).map((l) => l.id), [1, 2])
})

// ---- decoded barcode -> weight -------------------------------------------

test('parseScannedWeight converts decimal sticker text directly to a number', () => {
  assert.deepEqual(parseScannedWeight('31.700'), { ok: true, value: 31.7, text: '31.700' })
  assert.equal(parseScannedWeight('31.7').value, 31.7)
  assert.equal(parseScannedWeight('0.5').value, 0.5)
  assert.equal(parseScannedWeight('.5').value, 0.5)
  assert.equal(parseScannedWeight('+5.25').value, 5.25)
  assert.equal(parseScannedWeight('  31.700  ').value, 31.7)
  // Wedge/scanner readers often append a newline or NUL.
  assert.equal(parseScannedWeight('31.700\r\n').value, 31.7)
  assert.equal(parseScannedWeight('31.700\u0000').value, 31.7)
  assert.equal(parseScannedWeight('120').value, 120)
})

test('parseScannedWeight rejects invalid, zero and negative barcode text', () => {
  const bad = ['', '   ', null, undefined, 'abc', '31.7 kg', '31,700', '1e3',
    'NaN', 'Infinity', '12.3.4', '--5', '31.700.5', 'BOX-1', '31,700.00']
  for (const value of bad) {
    assert.equal(parseScannedWeight(value).ok, false, `should reject ${String(value)}`)
  }
  assert.equal(parseScannedWeight('0').ok, false)
  assert.equal(parseScannedWeight('0.000').ok, false)
  assert.equal(parseScannedWeight('-3.2').ok, false)
  assert.equal(parseScannedWeight('-0.001').ok, false)
})

// ---- repeated camera frames vs. intentional identical scans --------------

test('scanGateDecision suppresses repeated frames of one visible sticker', () => {
  const t0 = 1_000
  const first = scanGateDecision(null, '31.700', t0)
  assert.equal(first.accept, true)
  const frame2 = scanGateDecision(first.gate, '31.700', t0 + 100)
  assert.equal(frame2.accept, false)
  const frame3 = scanGateDecision(frame2.gate, '31.700', t0 + 200)
  assert.equal(frame3.accept, false)
})

test('scanGateDecision accepts a second intentional scan of an IDENTICAL weight', () => {
  const t0 = 1_000
  const first = scanGateDecision(null, '31.700', t0)
  assert.equal(first.accept, true)
  // barcode left the camera view: no decode for longer than the gap
  const expired = expireScanGate(first.gate, t0 + SCAN_GAP_MS + 1)
  assert.equal(expired, null)
  const second = scanGateDecision(expired, '31.700', t0 + SCAN_GAP_MS + 1)
  assert.equal(second.accept, true)
  // the gap check also works even if the expiry interval has not fired yet
  const late = scanGateDecision(first.gate, '31.700', t0 + SCAN_GAP_MS + 10)
  assert.equal(late.accept, true)
})

test('scanGateDecision accepts different stickers immediately and allows re-arm', () => {
  const t0 = 1_000
  const a = scanGateDecision(null, '31.700', t0)
  assert.equal(a.accept, true)
  const b = scanGateDecision(a.gate, '29.450', t0 + 50)
  assert.equal(b.accept, true)
  const c = scanGateDecision(b.gate, '31.700', t0 + 100)
  assert.equal(c.accept, true)
  // explicit "scan next" re-arm allows an immediate identical read
  const rearmed = rearmScanGate()
  const d = scanGateDecision(rearmed, '31.700', t0 + 120)
  assert.equal(d.accept, true)
  assert.equal(expireScanGate({ code: '31.700', lastSeen: t0 }, t0 + SCAN_GAP_MS - 1).code, '31.700')
})

// ---- appending scanned weights to packaging-list lines -------------------

const starter = () => [{ sr_no: 1, gross_wt: '', less: '', net_wt: 0, lessTouched: false }]

test('addScannedWeight applies Default Less exactly once and computes Net WT', () => {
  const lines = addScannedWeight(starter(), 31.7, '3.200')
  assert.equal(lines.length, 1)
  assert.equal(lines[0].gross_wt, '31.7')
  assert.equal(lines[0].less, '3.200')
  assert.equal(lines[0].net_wt, calcNet(31.7, 3.2)) // 28.5
  assert.equal(lines[0].net_wt, 28.5)
  assert.equal(lines[0].sr_no, 1)
  assert.equal(lines[0].source, 'scan')
  assert.equal(lines[0].lessTouched, false)
})

test('addScannedWeight handles multiple scans and repeated IDENTICAL weights', () => {
  let lines = starter()
  lines = addScannedWeight(lines, 31.7, '3.2')
  lines = addScannedWeight(lines, 31.7, '3.2') // two different boxes, same weight
  lines = addScannedWeight(lines, 29.45, '3.2')
  lines = addScannedWeight(lines, 40.125, '3.2')
  assert.equal(lines.length, 4)
  assert.deepEqual(lines.map((l) => l.gross_wt), ['31.7', '31.7', '29.45', '40.125'])
  assert.deepEqual(lines.map((l) => l.less), ['3.2', '3.2', '3.2', '3.2'])
  assert.deepEqual(lines.map((l) => l.net_wt), [28.5, 28.5, 26.25, 36.925])
  assert.deepEqual(lines.map((l) => l.sr_no), [1, 2, 3, 4])
  assert.ok(lines.every((l) => l.source === 'scan'))
})

test('addScannedWeight preserves existing lines and a manually edited Less', () => {
  const existing = [
    { sr_no: 1, gross_wt: '10', less: '1', net_wt: 9, lessTouched: false },
    { sr_no: 2, gross_wt: '', less: '2.5', net_wt: -2.5, lessTouched: true, note: 'keep me' },
  ]
  const before = JSON.stringify(existing)
  const lines = addScannedWeight(existing, 31.7, '3.2')
  assert.equal(JSON.stringify(existing), before, 'input must not be mutated')
  assert.equal(lines[0].gross_wt, '10')
  assert.equal(lines[1].gross_wt, '31.7')
  assert.equal(lines[1].less, '2.5', 'custom Less is not overwritten')
  assert.equal(lines[1].lessTouched, true)
  assert.equal(lines[1].note, 'keep me')
  assert.equal(lines[1].net_wt, calcNet(31.7, 2.5))
  assert.equal(lines.length, 2)
})

test('addScannedWeight with no Default Less leaves Less blank and Net = Gross', () => {
  const lines = addScannedWeight(starter(), 31.7, '')
  assert.equal(lines[0].less, '')
  assert.equal(lines[0].net_wt, 31.7)
  const lines2 = addScannedWeight(lines, 12.345, null)
  assert.equal(lines2.length, 2)
  assert.equal(lines2[1].net_wt, 12.345)
})

test('calcNet is Gross WT - Less at full float precision', () => {
  assert.equal(calcNet('31.700', '3.200'), 28.5)
  assert.equal(calcNet(29.7, 3.2), 26.5)
  assert.equal(calcNet(0, 0), 0)
  assert.equal(calcNet('', ''), 0)
})

// ---- draft restoration + final Save payload -----------------------------

// Mirrors the form's scan handler: parse -> validate -> add -> persist.
function simulateScans(texts, lessDefault) {
  let lines = [{ sr_no: 1, gross_wt: '', less: '', net_wt: 0, lessTouched: false }]
  for (const text of texts) {
    const parsed = parseScannedWeight(text)
    if (!parsed.ok) continue // rejected scan leaves the lines untouched
    lines = addScannedWeight(lines, parsed.value, lessDefault)
  }
  return lines
}

test('scanned entries survive a draft save/restore JSON round-trip', () => {
  const lines = simulateScans(['31.700', 'abc', '0', '-2', '31.700', '29.450'], '3.200')
  assert.equal(lines.length, 3, 'invalid/zero/negative scans are rejected')
  const restored = JSON.parse(JSON.stringify({ lines, less_default: '3.200' }))
  assert.deepEqual(restored.lines.map((l) => l.gross_wt), ['31.7', '31.7', '29.45'])
  assert.deepEqual(restored.lines.map((l) => l.less), ['3.200', '3.200', '3.200'])
  assert.deepEqual(restored.lines.map((l) => l.net_wt), [28.5, 28.5, 26.25])
  assert.ok(restored.lines.every((l) => l.source === 'scan'))
  assert.ok(restored.lines.every((l) => l.lessTouched === false))
  // A restored draft is never considered empty, so it is kept in localStorage.
  assert.ok(restored.lines.some((l) => l.gross_wt !== '' && l.gross_wt != null))
})

test('scanned entries support Edit and Delete exactly like manual rows', () => {
  let lines = simulateScans(['31.700', '29.450', '40.125'], '3.2')
  // Edit (updateLine): change a scanned Gross, Net is recomputed with calcNet.
  lines[1] = { ...lines[1], gross_wt: '30', net_wt: calcNet(30, lines[1].less) }
  assert.equal(lines[1].gross_wt, '30')
  assert.equal(lines[1].net_wt, 26.8)
  assert.equal(lines[1].source, 'scan')
  // Delete (removeLine): filter + renumber.
  lines = lines.filter((_, idx) => idx !== 1).map((l, i) => ({ ...l, sr_no: i + 1 }))
  assert.deepEqual(lines.map((l) => l.gross_wt), ['31.7', '40.125'])
  assert.deepEqual(lines.map((l) => l.sr_no), [1, 2])
  assert.deepEqual(lines.map((l) => l.net_wt), [28.5, 36.925])
})

test('final Save payload contains every scanned box with Gross, Less and Net', () => {
  const lines = simulateScans(['31.700', '31.700', '29.450', '40.125'], '3.200')
  // Same mapping as payload() in PackagingList.jsx
  const payloadLines = lines.map((l, i) => ({
    sr_no: i + 1,
    gross_wt: l.gross_wt === '' || l.gross_wt == null ? 0 : Number(l.gross_wt),
    less: l.less === '' || l.less == null ? null : Number(l.less),
    net_wt: l.net_wt,
  }))
  assert.equal(payloadLines.length, 4)
  assert.deepEqual(payloadLines.map((l) => l.gross_wt), [31.7, 31.7, 29.45, 40.125])
  assert.deepEqual(payloadLines.map((l) => l.less), [3.2, 3.2, 3.2, 3.2])
  assert.deepEqual(payloadLines.map((l) => l.net_wt), [28.5, 28.5, 26.25, 36.925])
  assert.deepEqual(payloadLines.map((l) => l.sr_no), [1, 2, 3, 4])
  assert.equal(payloadLines.reduce((s, l) => s + l.gross_wt, 0).toFixed(3), '132.975')
})
