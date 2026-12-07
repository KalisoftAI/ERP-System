import { useEffect, useRef, useState } from 'react'
import { flushSync } from 'react-dom'
import { BrowserMultiFormatOneDReader } from '@zxing/browser'
import {
  Camera, CameraOff, CheckCircle2, AlertTriangle, ScanLine, X, Keyboard,
  Volume2, VolumeX, Timer,
} from 'lucide-react'
import { scanGateDecision, expireScanGate, rearmScanGate, SCAN_GAP_MS } from '../lib/packaging'
import {
  SCAN_ATTEMPT_DELAY, SCAN_SUCCESS_DELAY, GATE_POLL_MS, SCAN_FRAME,
  pickRearCameraId, cameraErrorText, SOUND,
} from '../lib/scanner'

/**
 * Mobile camera barcode scanner for the Packaging List module.
 *
 * The printed sticker barcode decodes DIRECTLY to the gross weight
 * (e.g. "31.700"). This component only reads the decoded text and hands it to
 * `onScan`; it does no lookup of any production / weighing record.
 *
 * Performance (measured in scanPerformance.test.js):
 *  - 1D-only reader instead of all-formats (no QR / DataMatrix / PDF417 work)
 *  - 960x540 instead of 1280x720 -> less full-frame binarization work
 *  - 40ms between attempts / 50ms after success (ZXing defaults are 500ms)
 *  - exact rear-camera deviceId when available, one getUserMedia call
 *
 * Repeated decodes of the same still-visible barcode are suppressed by the
 * unchanged "barcode left the frame" gate. Identical weights from two
 * intentional scans are still accepted (gap, or the Scan Next button).
 */
async function findRearCameraId() {
  try {
    // labels are hidden until permission is granted; facingMode still works
    const devices = await navigator.mediaDevices.enumerateDevices()
    return pickRearCameraId(devices)
  } catch {
    return null
  }
}

export default function BarcodeScanner({ onScan, onClose }) {
  const videoRef = useRef(null)
  const controlsRef = useRef(null)
  const gateRef = useRef(null)
  const onScanRef = useRef(onScan)
  const audioRef = useRef(null)
  const cancelledRef = useRef(false)
  const initStartRef = useRef(0)

  const [cameraState, setCameraState] = useState('starting') // starting | live | error
  const [cameraError, setCameraError] = useState('')
  const [status, setStatus] = useState(null) // { type, text }
  const [accepted, setAccepted] = useState(0)
  const [rejected, setRejected] = useState(0)
  const [manual, setManual] = useState('')
  const [soundOn, setSoundOn] = useState(true)
  const [audioReady, setAudioReady] = useState(true)
  const [initMs, setInitMs] = useState(null)
  const [lastMs, setLastMs] = useState(null)

  useEffect(() => { onScanRef.current = onScan }, [onScan])

  // ---- Web Audio ---------------------------------------------------------
  // Lazily created. Mobile browsers (iOS especially) keep a new AudioContext
  // suspended until a user gesture; the Sound button unlocks it explicitly.
  const getCtx = () => {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext
      if (!Ctx) return null
      if (!audioRef.current) audioRef.current = new Ctx()
      return audioRef.current
    } catch {
      return null
    }
  }

  const withRunningCtx = (play) => {
    const ctx = getCtx()
    if (!ctx) { setAudioReady(false); return }
    const run = () => {
      if (ctx.state === 'running') play(ctx)
      else setAudioReady(false)
    }
    if (ctx.state === 'suspended') ctx.resume().then(run).catch(() => setAudioReady(false))
    else run()
  }

  const unlockAudio = () => {
    const ctx = getCtx()
    if (!ctx) { setAudioReady(false); return }
    // A silent blip inside a user gesture unlocks WebKit/iOS audio.
    try {
      const osc = ctx.createOscillator()
      const gain = ctx.createGain()
      gain.gain.value = 0.0001
      osc.connect(gain)
      gain.connect(ctx.destination)
      osc.start(ctx.currentTime)
      osc.stop(ctx.currentTime + 0.02)
    } catch { /* ignore */ }
    if (ctx.state === 'suspended') {
      ctx.resume().then(() => setAudioReady(ctx.state === 'running')).catch(() => setAudioReady(false))
    } else {
      setAudioReady(ctx.state === 'running')
    }
  }

  // Two ascending triangle tones: louder (0.22 vs 0.08), ~0.26s (vs 0.12s),
  // with soft attack/decay so there is no click on phone speakers.
  const successTone = (ctx) => {
    const t = ctx.currentTime
    const master = ctx.createGain()
    master.gain.value = 1
    master.connect(ctx.destination)
    for (const note of SOUND.success.notes) {
      const osc = ctx.createOscillator()
      const gain = ctx.createGain()
      osc.type = 'triangle'
      osc.frequency.setValueAtTime(note.f, t + note.at)
      gain.gain.setValueAtTime(0.0001, t + note.at)
      gain.gain.exponentialRampToValueAtTime(SOUND.success.gain, t + note.at + 0.012)
      gain.gain.exponentialRampToValueAtTime(0.0001, t + note.at + note.dur)
      osc.connect(gain)
      gain.connect(master)
      osc.start(t + note.at)
      osc.stop(t + note.at + note.dur + 0.01)
    }
  }

  const errorTone = (ctx) => {
    const t = ctx.currentTime
    const osc = ctx.createOscillator()
    const gain = ctx.createGain()
    osc.type = 'triangle'
    osc.frequency.setValueAtTime(SOUND.error.start, t)
    osc.frequency.exponentialRampToValueAtTime(SOUND.error.end, t + SOUND.error.dur * 0.9)
    gain.gain.setValueAtTime(0.0001, t)
    gain.gain.exponentialRampToValueAtTime(SOUND.error.gain, t + 0.01)
    gain.gain.exponentialRampToValueAtTime(0.0001, t + SOUND.error.dur)
    osc.connect(gain)
    gain.connect(ctx.destination)
    osc.start(t)
    osc.stop(t + SOUND.error.dur + 0.01)
  }

  const vibrate = (pattern) => {
    try { navigator.vibrate?.(pattern) } catch { /* not supported */ }
  }

  const playSuccess = () => {
    if (soundOn) withRunningCtx(successTone)
    vibrate(SOUND.vibrateSuccess)
  }
  const playError = () => {
    if (soundOn) withRunningCtx(errorTone)
    vibrate(SOUND.vibrateError)
  }

  // ---- Scan pipeline -----------------------------------------------------
  const acceptText = (text) => {
    const t0 = performance.now()
    let outcome
    // flushSync makes the success banner AND the new weight row appear in the
    // same frame as the decode, instead of waiting for React's next batch.
    flushSync(() => {
      outcome = onScanRef.current(text) || { ok: false, message: 'Scan rejected.' }
      setStatus({ type: outcome.ok ? 'success' : 'error', text: outcome.message })
      if (outcome.ok) setAccepted((n) => n + 1)
      else setRejected((n) => n + 1)
    })
    setLastMs(Math.round((performance.now() - t0) * 10) / 10)
    if (outcome.ok) playSuccess()
    else playError()
  }

  // Start the rear camera once. The stream stays live for continuous scanning.
  useEffect(() => {
    cancelledRef.current = false
    if (!navigator.mediaDevices?.getUserMedia) {
      setCameraState('error')
      setCameraError('Camera is unavailable. Open the app over HTTPS (or localhost) and allow camera access, or use manual entry below.')
      return undefined
    }
    initStartRef.current = performance.now()

    const onResult = (result) => {
      if (cancelledRef.current || !result) return
      const text = result.getText()
      const now = Date.now()
      const decision = scanGateDecision(gateRef.current, text, now, SCAN_GAP_MS)
      gateRef.current = decision.gate
      if (decision.accept) acceptText(text)
    }

    const makeReader = () => new BrowserMultiFormatOneDReader(null, {
      delayBetweenScanAttempts: SCAN_ATTEMPT_DELAY,
      delayBetweenScanSuccess: SCAN_SUCCESS_DELAY,
    })

    const start = async () => {
      const rearId = await findRearCameraId()
      if (cancelledRef.current) return null
      const video = {
        ...(rearId ? { deviceId: { exact: rearId } } : { facingMode: { ideal: 'environment' } }),
        ...SCAN_FRAME,
        advanced: [{ focusMode: 'continuous' }],
      }
      const reader = makeReader()
      try {
        return await reader.decodeFromConstraints({ audio: false, video }, videoRef.current, onResult)
      } catch (err) {
        // Exact deviceId can be stale on some Android devices: retry with a
        // plain rear-facing constraint on a fresh reader.
        if (!rearId) throw err
        const retry = makeReader()
        return retry.decodeFromConstraints(
          { audio: false, video: { facingMode: { ideal: 'environment' }, width: { ideal: 960 } } },
          videoRef.current, onResult,
        )
      }
    }

    start().then((controls) => {
      if (cancelledRef.current) { controls?.stop(); return }
      controlsRef.current = controls
      setInitMs(Math.round(performance.now() - initStartRef.current))
      setCameraState('live')
      setCameraError('')
    }).catch((err) => {
      if (cancelledRef.current) return
      setCameraState('error')
      setCameraError(cameraErrorText(err))
    })

    // Clear the de-dup gate once the barcode has left the camera view.
    const expiry = setInterval(() => {
      gateRef.current = expireScanGate(gateRef.current, Date.now(), SCAN_GAP_MS)
    }, GATE_POLL_MS)

    return () => {
      cancelledRef.current = true
      clearInterval(expiry)
      try { controlsRef.current?.stop() } catch { /* already stopped */ }
      const videoEl = videoRef.current
      if (videoEl?.srcObject) {
        try { videoEl.srcObject.getTracks().forEach((t) => t.stop()) } catch { /* ignore */ }
        videoEl.srcObject = null
      }
      try { audioRef.current?.close() } catch { /* ignore */ }
      audioRef.current = null
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const rearm = () => {
    gateRef.current = rearmScanGate()
    setStatus({ type: 'info', text: 'Ready — scan the next sticker. The same weight is allowed.' })
  }

  const submitManual = () => {
    const text = manual.trim()
    if (!text) return
    // Manual entry is an explicit user action, so it bypasses the camera gate.
    gateRef.current = rearmScanGate()
    acceptText(text)
    setManual('')
  }

  const toggleSound = () => {
    const next = !soundOn
    setSoundOn(next)
    if (next) unlockAudio()
  }

  return (
    <div className="rounded-xl border border-slate-200 bg-white p-3 sm:p-4">
      <div className="flex items-start justify-between gap-2 mb-3">
        <div className="min-w-0">
          <h5 className="flex items-center gap-2 text-sm font-semibold text-slate-800">
            <ScanLine size={16} className="text-blue-700" /> Barcode Scanner
          </h5>
          <p className="mt-0.5 text-xs text-slate-500">
            Rear camera · 1D barcodes · one sticker = one box
          </p>
        </div>
        <button type="button" onClick={onClose} title="Close scanner"
          className="shrink-0 rounded-lg p-2.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700">
          <X size={18} />
        </button>
      </div>

      <div className="relative aspect-[4/3] w-full overflow-hidden rounded-xl bg-slate-900">
        <video ref={videoRef} className="h-full w-full object-cover" muted playsInline autoPlay />
        <div className="pointer-events-none absolute inset-0 flex items-center justify-center">
          <div className="relative h-24 w-4/5 overflow-hidden rounded-lg border-2 border-emerald-400/90 shadow-[0_0_0_9999px_rgba(15,23,42,0.22)]">
            <span className="scan-sweep" />
          </div>
        </div>
        {cameraState !== 'live' && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 px-6 text-center text-sm text-white">
            {cameraState === 'starting' ? (
              <>
                <Camera size={28} className="animate-pulse" />
                <span>Starting rear camera…</span>
              </>
            ) : (
              <>
                <CameraOff size={28} />
                <span className="leading-relaxed">{cameraError}</span>
              </>
            )}
          </div>
        )}
        {cameraState === 'live' && (
          <div className="absolute left-2 top-2 flex flex-wrap gap-1.5">
            <span className="rounded-full bg-emerald-500/90 px-2.5 py-1 text-[11px] font-semibold text-white">
              ● Camera live
            </span>
            {initMs != null && (
              <span className="rounded-full bg-slate-900/70 px-2.5 py-1 text-[11px] font-medium text-white">
                ready in {initMs} ms
              </span>
            )}
          </div>
        )}
      </div>

      {/* Immediate, high-contrast feedback */}
      {status && (
        <div role="status" className={`mt-3 flex items-start gap-2.5 rounded-xl px-3 py-3 text-sm font-semibold sm:text-base ${
          status.type === 'success' ? 'bg-green-50 text-green-800 border border-green-300 ring-1 ring-green-100'
            : status.type === 'error' ? 'bg-red-50 text-red-800 border border-red-300 ring-1 ring-red-100'
              : 'bg-blue-50 text-blue-800 border border-blue-300'
        }`}>
          {status.type === 'success' ? <CheckCircle2 size={19} className="mt-0.5 shrink-0" />
            : status.type === 'error' ? <AlertTriangle size={19} className="mt-0.5 shrink-0" />
              : <ScanLine size={19} className="mt-0.5 shrink-0" />}
          <span className="min-w-0 break-words">{status.text}</span>
        </div>
      )}

      <div className="mt-3 grid grid-cols-2 gap-2 sm:flex sm:flex-wrap">
        <button type="button" onClick={rearm}
          className="btn btn-secondary min-h-[52px] flex-1 justify-center text-sm sm:text-base">
          <ScanLine size={18} /> Scan Next
        </button>
        <button type="button" onClick={toggleSound}
          title={soundOn ? 'Mute scan beep' : 'Enable scan beep (tap to unlock audio)'}
          className={`btn min-h-[52px] flex-1 justify-center text-sm sm:text-base ${soundOn ? 'btn-secondary' : 'btn-ghost border border-slate-200'}`}>
          {soundOn ? <Volume2 size={18} /> : <VolumeX size={18} />}
          Sound {soundOn ? 'On' : 'Off'}
        </button>
      </div>

      {soundOn && !audioReady && (
        <p className="mt-2 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800">
          Audio is blocked by this browser. Tap <strong>Sound On</strong> once to enable the beep — vibration still works.
        </p>
      )}

      <div className="mt-3 border-t border-slate-200 pt-3">
        <label htmlFor="scan-manual" className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-slate-600">
          <Keyboard size={13} /> Camera not working? Enter weight manually
        </label>
        <div className="flex gap-2">
          <input
            id="scan-manual"
            type="text"
            inputMode="decimal"
            value={manual}
            onChange={(e) => setManual(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); submitManual() } }}
            placeholder="e.g. 31.700"
            className="input min-h-[52px] min-w-0 flex-1 text-base"
          />
          <button type="button" onClick={submitManual}
            className="btn btn-primary min-h-[52px] shrink-0 px-6 text-sm sm:text-base">
            Add
          </button>
        </div>
      </div>

      <p className="mt-3 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-slate-500">
        <span><strong className="text-slate-700">{accepted}</strong> box{accepted === 1 ? '' : 'es'} added</span>
        {rejected > 0 && <span>· {rejected} rejected</span>}
        {lastMs != null && <span className="inline-flex items-center gap-1"><Timer size={12} /> response {lastMs} ms</span>}
        <span>· camera stays on for continuous scanning</span>
      </p>
    </div>
  )
}
