import test from 'node:test'
import assert from 'node:assert/strict'
import {
  SCAN_ATTEMPT_DELAY, SCAN_SUCCESS_DELAY, GATE_POLL_MS, SCAN_FRAME,
  prefersBackCamera, pickRearCameraId, cameraErrorText, SOUND,
  successChimeSeconds,
} from './scanner.js'
import {
  parseScannedWeight, scanGateDecision, expireScanGate, rearmScanGate,
  addScannedWeight, calcNet, SCAN_GAP_MS,
} from './packaging.js'

// ---- camera selection ----------------------------------------------------

test('rear camera is prioritised by device label, with a safe fallback', () => {
  const devices = [
    { kind: 'audioinput', label: 'Microphone', deviceId: 'mic' },
    { kind: 'videoinput', label: 'Integrated Camera (front)', deviceId: 'front' },
    { kind: 'videoinput', label: 'Camera 0, facing back', deviceId: 'back-1' },
    { kind: 'videoinput', label: 'USB camera', deviceId: 'usb' },
  ]
  assert.equal(pickRearCameraId(devices), 'back-1')
  assert.equal(pickRearCameraId([{ kind: 'videoinput', label: '', deviceId: 'x' }]), null)
  assert.equal(pickRearCameraId([]), null)
  assert.equal(pickRearCameraId(null), null)
  assert.equal(prefersBackCamera('rear camera'), true)
  assert.equal(prefersBackCamera('environment'), true)
  assert.equal(prefersBackCamera('front'), false)
  assert.equal(pickRearCameraId([
    { kind: 'videoinput', label: 'front', deviceId: 'f' },
    { kind: 'videoinput', label: 'Rear Facing', deviceId: 'r' },
  ]), 'r')
})

test('camera permission / device errors produce actionable guidance', () => {
  for (const name of ['NotAllowedError', 'PermissionDeniedError']) {
    assert.match(cameraErrorText({ name }), /permission/i)
  }
  for (const name of ['NotFoundError', 'DevicesNotFoundError']) {
    assert.match(cameraErrorText({ name }), /no camera/i)
  }
  for (const name of ['NotReadableError', 'TrackStartError']) {
    assert.match(cameraErrorText({ name }), /busy/i)
  }
  assert.match(cameraErrorText({ name: 'OverconstrainedError' }), /manually/i)
  assert.match(cameraErrorText({ name: 'SomethingElse' }), /HTTPS/i)
  assert.match(cameraErrorText(null), /HTTPS/i)
  // Every message keeps manual entry as the fallback.
  for (const name of ['NotAllowedError', 'NotFoundError', 'NotReadableError', 'OverconstrainedError']) {
    assert.match(cameraErrorText({ name }), /manually/i)
  }
})

// ---- sound + vibration ---------------------------------------------------

test('success beep is louder and longer than the previous single tone', () => {
  const OLD = { gain: 0.08, seconds: 0.12 }
  assert.ok(SOUND.success.gain > OLD.gain * 2, 'gain must be at least 2x the old 0.08')
  assert.ok(successChimeSeconds() > OLD.seconds * 1.8, 'chime must be noticeably longer')
  assert.equal(SOUND.success.notes.length, 2)
  assert.ok(SOUND.success.notes[1].f > SOUND.success.notes[0].f, 'rising two-tone chime')
  assert.ok(SOUND.error.gain > 0 && SOUND.error.gain < SOUND.success.gain)
})

test('vibration feedback exists and distinguishes success from error', () => {
  assert.ok(SOUND.vibrateSuccess > 0)
  assert.ok(Array.isArray(SOUND.vibrateError) && SOUND.vibrateError.length > 1)
  assert.notDeepEqual(SOUND.vibrateError, SOUND.vibrateSuccess)
})

test('scan loop delays are tuned down from the 500ms ZXing defaults', () => {
  assert.ok(SCAN_ATTEMPT_DELAY < 120, 'faster than the old 120ms attempt delay')
  assert.ok(SCAN_SUCCESS_DELAY < 500, 'no more 500ms pause after each success')
  assert.ok(GATE_POLL_MS < SCAN_GAP_MS)
  assert.ok(SCAN_FRAME.width.ideal < 1280, 'smaller decode frame')
  assert.ok(SCAN_FRAME.frameRate.max <= 30)
})

// ---- repeated scans / identical weights / calculations -------------------

test('repeated frames of one visible sticker are suppressed, identical intentional scans are not', () => {
  const t0 = 10_000
  const first = scanGateDecision(null, '31.700', t0)
  assert.equal(first.accept, true)
  const dup = scanGateDecision(first.gate, '31.700', t0 + 50)
  assert.equal(dup.accept, false, 'same visible barcode frame must be ignored')
  const clearedAt = dup.gate.lastSeen + SCAN_GAP_MS + 1
  const cleared = expireScanGate(dup.gate, clearedAt)
  assert.equal(cleared, null)
  const second = scanGateDecision(cleared, '31.700', clearedAt)
  assert.equal(second.accept, true, 'identical weight from a new sticker is allowed')
  assert.equal(scanGateDecision(rearmScanGate(), '31.700', t0 + 20).accept, true)
})

test('scanned weights keep Gross WT / Default Less / Net WT behaviour', () => {
  let lines = [{ sr_no: 1, gross_wt: '', less: '', net_wt: 0, lessTouched: false }]
  for (const text of ['31.700', '31.700', '29.450', '40.125']) {
    const parsed = parseScannedWeight(text)
    assert.equal(parsed.ok, true)
    lines = addScannedWeight(lines, parsed.value, '3.200')
  }
  assert.deepEqual(lines.map((l) => l.gross_wt), ['31.7', '31.7', '29.45', '40.125'])
  assert.deepEqual(lines.map((l) => l.less), ['3.200', '3.200', '3.200', '3.200'])
  assert.deepEqual(lines.map((l) => l.net_wt), [28.5, 28.5, 26.25, 36.925])
  assert.equal(calcNet(31.7, 3.2), 28.5)
  assert.equal(parseScannedWeight('0').ok, false)
  assert.equal(parseScannedWeight('-3.2').ok, false)
  assert.equal(parseScannedWeight('31.7 kg').ok, false)
})
