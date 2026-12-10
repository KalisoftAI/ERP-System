/**
 * Scan-performance regression + measurement.
 *
 * Generates a REAL Code 128 barcode of the exact sticker payload ("31.700"),
 * then measures the per-frame decode cost of:
 *   - BEFORE: MultiFormatReader (all formats: 1D + QR + DataMatrix + PDF417 + Aztec)
 *   - AFTER : MultiFormatOneDReader (1D formats only, as used by the optimized scanner)
 *
 * It also measures the scan pipeline (dedup gate + parse + append) and prints
 * the estimated end-to-end response using the scanner loop delays.
 * Run: node --test src/lib/scanPerformance.test.js
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import zxing from '@zxing/library'

const {
  MultiFormatWriter, MultiFormatReader, MultiFormatOneDReader,
  BarcodeFormat, RGBLuminanceSource, HybridBinarizer, BinaryBitmap,
} = zxing
import {
  parseScannedWeight, scanGateDecision, addScannedWeight, SCAN_GAP_MS,
} from './packaging.js'

// Loop delays from BarcodeScanner.jsx (before optimization) and after.
const BEFORE = { attempt: 120, success: 500, label: 'before' }
const AFTER = { attempt: 40, success: 50, label: 'after' }

// @zxing/library ships readers (not writers) for 1D barcodes, so build a real
// Code 128B symbol from the reader's own pattern table. This is a genuine
// scannable barcode of the exact sticker payload "31.700".
function makeBarcodeBitmap(text = '31.700') {
  const P = zxing.Code128Reader.CODE_PATTERNS
  const codes = [104] // START B
  for (const ch of text) codes.push(ch.charCodeAt(0) - 32)
  let sum = 104
  for (let i = 1; i < codes.length; i++) sum += i * codes[i]
  codes.push(sum % 103) // checksum
  codes.push(106)       // STOP (13 modules)

  const modulePx = 3
  const quiet = 12 * modulePx
  const bits = []
  for (const code of codes) {
    let bar = true
    for (const w of Array.from(P[code])) {
      for (let k = 0; k < w * modulePx; k++) bits.push(bar ? 1 : 0)
      bar = !bar
    }
  }
  const width = bits.length + 2 * quiet
  const height = 60
  const lum = new Uint8ClampedArray(width * height).fill(255)
  for (let y = 0; y < height; y++) {
    const off = y * width
    for (let x = 0; x < bits.length; x++) {
      if (bits[x]) lum[off + quiet + x] = 0
    }
  }
  return new BinaryBitmap(new HybridBinarizer(new RGBLuminanceSource(lum, width, height)))
}

function stats(samples) {
  const s = [...samples].sort((a, b) => a - b)
  return {
    avg: s.reduce((a, b) => a + b, 0) / s.length,
    p50: s[Math.floor(s.length * 0.5)],
    p95: s[Math.floor(s.length * 0.95)],
    min: s[0],
    max: s[s.length - 1],
  }
}

// A realistic camera frame between stickers: mostly noise, no barcode.
// This is the common case for the continuous decode loop, so its cost matters.
function makeNoBarcodeBitmap(width = 640, height = 360) {
  const lum = new Uint8ClampedArray(width * height)
  let seed = 12345
  for (let i = 0; i < lum.length; i++) {
    seed = (seed * 1103515245 + 12345) & 0x7fffffff
    lum[i] = 190 + (seed % 60)
  }
  return new BinaryBitmap(new HybridBinarizer(new RGBLuminanceSource(lum, width, height)))
}

function measure(reader, bitmap, iterations = 120) {
  const samples = []
  for (let i = 0; i < iterations; i++) {
    const t0 = performance.now()
    const result = reader.decode(bitmap, null)
    const dt = performance.now() - t0
    assert.equal(result.getText(), '31.700')
    samples.push(dt)
  }
  return stats(samples)
}

function measureNoBarcode(reader, bitmap, iterations = 40) {
  const samples = []
  // ZXing logs expected NotFoundException stacks; keep the report readable.
  const origWarn = console.warn
  const origError = console.error
  console.warn = () => {}
  console.error = () => {}
  try {
    for (let i = 0; i < iterations; i++) {
      const t0 = performance.now()
      try { reader.decode(bitmap, null) } catch { /* NotFound is expected */ }
      samples.push(performance.now() - t0)
    }
  } finally {
    console.warn = origWarn
    console.error = origError
  }
  return stats(samples)
}

function measurePipeline(iterations = 2000) {
  const samples = []
  let lines = [{ sr_no: 1, gross_wt: '', less: '', net_wt: 0, lessTouched: false }]
  for (let i = 0; i < iterations; i++) {
    const t0 = performance.now()
    const parsed = parseScannedWeight('31.700')
    const gate = scanGateDecision(null, '31.700', i * 2000, SCAN_GAP_MS)
    if (parsed.ok && gate.accept) lines = addScannedWeight(lines, parsed.value, '3.2')
    samples.push(performance.now() - t0)
  }
  return stats(samples)
}

test('optimized 1D-only decoder still reads the real "31.700" sticker payload', () => {
  const bitmap = makeBarcodeBitmap()
  const all = new MultiFormatReader()
  const oneD = new MultiFormatOneDReader(null)
  assert.equal(all.decode(bitmap, null).getText(), '31.700')
  assert.equal(oneD.decode(bitmap, null).getText(), '31.700')
})

test('measure decode + pipeline + estimated scan response (before vs after)', () => {
  const bitmap = makeBarcodeBitmap()
  // warm up JIT
  for (let i = 0; i < 20; i++) {
    new MultiFormatReader().decode(bitmap, null)
    new MultiFormatOneDReader(null).decode(bitmap, null)
  }

  const beforeDecode = measure(new MultiFormatReader(), bitmap)
  const afterDecode = measure(new MultiFormatOneDReader(null), bitmap)
  // Current camera asks for 1280x720 + all formats; optimized camera asks for
  // 960x540 + 1D-only. Frame cost is dominated by full-frame binarization.
  const blank720 = makeNoBarcodeBitmap(1280, 720)
  const blank540 = makeNoBarcodeBitmap(960, 540)
  const beforeBlank = measureNoBarcode(new MultiFormatReader(), blank720, 20)
  const afterBlank = measureNoBarcode(new MultiFormatOneDReader(null), blank540, 30)
  const pipeline = measurePipeline()

  const fmt = (s) => `avg ${s.avg.toFixed(3)}ms / p50 ${s.p50.toFixed(3)}ms / p95 ${s.p95.toFixed(3)}ms`
  console.log('\n--- REAL Code128 "31.700" decode (per camera frame, Node) ---')
  console.log('  BEFORE all-formats MultiFormatReader :', fmt(beforeDecode))
  console.log('  AFTER  1D-only MultiFormatOneDReader :', fmt(afterDecode))
  console.log('  decode speedup                       :',
    (beforeDecode.avg / afterDecode.avg).toFixed(2) + 'x')
  console.log('\n--- Empty/no-barcode camera frame (common case) ---')
  console.log('  BEFORE 1280x720 all-formats :', fmt(beforeBlank))
  console.log('  AFTER   960x540 1D-only     :', fmt(afterBlank))
  console.log('  frame speedup               :', (beforeBlank.avg / afterBlank.avg).toFixed(2) + 'x')
  console.log('\n--- Scan pipeline (gate + parse + append) ---')
  console.log(' ', fmt(pipeline))
  console.log('\n--- Estimated scan response (decode p50 + loop delay + pipeline p50) ---')
  const estimate = (cfg, decode) => (decode.p50 + cfg.success + pipeline.p50).toFixed(1)
  const beforeMs = estimate(BEFORE, beforeDecode)
  const afterMs = estimate(AFTER, afterDecode)
  console.log(`  BEFORE: ${beforeDecode.p50.toFixed(2)} + ${BEFORE.success}ms success-delay + ${pipeline.p50.toFixed(3)} = ${beforeMs} ms`)
  console.log(`  AFTER : ${afterDecode.p50.toFixed(2)} + ${AFTER.success}ms success-delay + ${pipeline.p50.toFixed(3)} = ${afterMs} ms`)
  console.log(`  improvement: ${(Number(beforeMs) / Number(afterMs)).toFixed(2)}x faster`)
  console.log('\n--- Continuous frame throughput (empty frames) ---')
  console.log(`  BEFORE: 1 frame / (${beforeBlank.p50.toFixed(2)} + ${BEFORE.attempt}ms) = ${(1000 / (beforeBlank.p50 + BEFORE.attempt)).toFixed(1)} fps`)
  console.log(`  AFTER : 1 frame / (${afterBlank.p50.toFixed(2)} + ${AFTER.attempt}ms) = ${(1000 / (afterBlank.p50 + AFTER.attempt)).toFixed(1)} fps\n`)

  // Guard: restricting to 1D must not regress decoding accuracy or be slower.
  assert.ok(afterDecode.avg <= beforeDecode.avg * 1.35,
    '1D-only decoder must not be materially slower than all-formats')
  assert.equal(parseScannedWeight('31.700').value, 31.7)
})
