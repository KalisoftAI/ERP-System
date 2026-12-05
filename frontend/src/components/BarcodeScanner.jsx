import { useEffect, useRef, useState } from 'react'
import { BrowserMultiFormatReader } from '@zxing/browser'
import { Camera, CameraOff, CheckCircle2, AlertTriangle, ScanLine, X, Keyboard } from 'lucide-react'
import { scanGateDecision, expireScanGate, rearmScanGate, SCAN_GAP_MS } from '../lib/packaging'

/**
 * Mobile camera barcode scanner for the Packaging List module.
 *
 * The printed sticker barcode decodes DIRECTLY to the gross weight
 * (e.g. "31.700"). This component only reads the decoded text and hands it to
 * `onScan`; it does no lookup of any production / weighing record.
 *
 * Repeated decodes of the same still-visible barcode are suppressed by a
 * "barcode left the frame" gate. Identical weights from two intentional scans
 * are still accepted (once the code disappears, or after tapping Scan Next).
 */
export default function BarcodeScanner({ onScan, onClose }) {
  const videoRef = useRef(null)
  const controlsRef = useRef(null)
  const gateRef = useRef(null)
  const onScanRef = useRef(onScan)
  const audioRef = useRef(null)
  const cancelledRef = useRef(false)

  const [cameraState, setCameraState] = useState('starting') // starting | live | error
  const [cameraError, setCameraError] = useState('')
  const [status, setStatus] = useState(null) // { type: 'success'|'error'|'info', text }
  const [accepted, setAccepted] = useState(0)
  const [rejected, setRejected] = useState(0)
  const [manual, setManual] = useState('')

  useEffect(() => { onScanRef.current = onScan }, [onScan])

  const beep = () => {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext
      if (!Ctx) return
      if (!audioRef.current) audioRef.current = new Ctx()
      const ctx = audioRef.current
      if (ctx.state === 'suspended') ctx.resume().catch(() => {})
      const osc = ctx.createOscillator()
      const gain = ctx.createGain()
      osc.connect(gain)
      gain.connect(ctx.destination)
      osc.type = 'sine'
      osc.frequency.value = 880
      const t = ctx.currentTime
      gain.gain.setValueAtTime(0.0001, t)
      gain.gain.exponentialRampToValueAtTime(0.08, t + 0.01)
      gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.11)
      osc.start(t)
      osc.stop(t + 0.12)
    } catch { /* audio feedback is optional */ }
  }

  const acceptText = (text) => {
    const outcome = onScanRef.current(text) || { ok: false, message: 'Scan rejected.' }
    setStatus({ type: outcome.ok ? 'success' : 'error', text: outcome.message })
    if (outcome.ok) {
      setAccepted((n) => n + 1)
      beep()
      try { navigator.vibrate?.(60) } catch { /* vibration optional */ }
    } else {
      setRejected((n) => n + 1)
    }
  }

  // Start the rear camera once. The stream stays live for continuous scanning.
  useEffect(() => {
    cancelledRef.current = false
    if (!navigator.mediaDevices?.getUserMedia) {
      setCameraState('error')
      setCameraError('Camera is unavailable. Open the app over HTTPS (or localhost) and allow camera access, or use manual entry below.')
      return undefined
    }

    const reader = new BrowserMultiFormatReader(undefined, { delayBetweenScanAttempts: 120 })
    const constraints = {
      audio: false,
      video: {
        facingMode: { ideal: 'environment' },
        width: { ideal: 1280 },
        height: { ideal: 720 },
      },
    }

    reader.decodeFromConstraints(constraints, videoRef.current, (result) => {
      if (cancelledRef.current || !result) return
      const text = result.getText()
      const now = Date.now()
      const decision = scanGateDecision(gateRef.current, text, now, SCAN_GAP_MS)
      gateRef.current = decision.gate
      if (decision.accept) acceptText(text)
    }).then((controls) => {
      if (cancelledRef.current) { controls.stop(); return }
      controlsRef.current = controls
      setCameraState('live')
      setCameraError('')
    }).catch((err) => {
      if (cancelledRef.current) return
      setCameraState('error')
      const name = err?.name || ''
      const hint = name === 'NotAllowedError'
        ? 'Camera permission was denied. Allow camera access, or use manual entry below.'
        : name === 'NotFoundError'
          ? 'No camera was found on this device. Use manual entry below.'
          : 'Could not start the camera. Use manual entry below.'
      setCameraError(hint)
    })

    // Clear the de-dup gate once the barcode has left the camera view.
    const expiry = setInterval(() => {
      gateRef.current = expireScanGate(gateRef.current, Date.now(), SCAN_GAP_MS)
    }, 200)

    return () => {
      cancelledRef.current = true
      clearInterval(expiry)
      try { controlsRef.current?.stop() } catch { /* already stopped */ }
      const video = videoRef.current
      if (video?.srcObject) {
        try { video.srcObject.getTracks().forEach((t) => t.stop()) } catch { /* ignore */ }
        video.srcObject = null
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

  return (
    <div className="rounded-xl border border-slate-200 bg-white p-3 sm:p-4">
      <div className="flex items-start justify-between gap-2 mb-3">
        <div className="min-w-0">
          <h5 className="flex items-center gap-2 text-sm font-semibold text-slate-800">
            <ScanLine size={16} className="text-blue-700" /> Barcode Scanner
          </h5>
          <p className="mt-0.5 text-xs text-slate-500">
            Rear camera · reads the printed weight directly · one sticker = one box
          </p>
        </div>
        <button type="button" onClick={onClose} title="Close scanner"
          className="shrink-0 rounded-lg p-2 text-slate-400 hover:bg-slate-100 hover:text-slate-700">
          <X size={18} />
        </button>
      </div>

      <div className="relative aspect-[4/3] w-full overflow-hidden rounded-lg bg-slate-900">
        <video ref={videoRef} className="h-full w-full object-cover" muted playsInline autoPlay />
        <div className="pointer-events-none absolute inset-0 flex items-center justify-center">
          <div className="h-20 w-4/5 rounded-lg border-2 border-emerald-400/80 shadow-[0_0_0_9999px_rgba(15,23,42,0.18)]" />
        </div>
        {cameraState !== 'live' && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 px-6 text-center text-sm text-white">
            {cameraState === 'starting' ? (
              <>
                <Camera size={26} className="animate-pulse" />
                <span>Starting camera…</span>
              </>
            ) : (
              <>
                <CameraOff size={26} />
                <span>{cameraError}</span>
              </>
            )}
          </div>
        )}
        {cameraState === 'live' && (
          <span className="absolute left-2 top-2 rounded-full bg-emerald-500/90 px-2.5 py-1 text-[11px] font-semibold text-white">
            ● Camera live
          </span>
        )}
      </div>

      {status && (
        <div className={`mt-3 flex items-start gap-2 rounded-lg p-3 text-sm font-medium ${
          status.type === 'success' ? 'bg-green-50 text-green-700 border border-green-200'
            : status.type === 'error' ? 'bg-red-50 text-red-700 border border-red-200'
              : 'bg-blue-50 text-blue-700 border border-blue-200'
        }`}>
          {status.type === 'success' ? <CheckCircle2 size={17} className="mt-0.5 shrink-0" />
            : status.type === 'error' ? <AlertTriangle size={17} className="mt-0.5 shrink-0" />
              : <ScanLine size={17} className="mt-0.5 shrink-0" />}
          <span>{status.text}</span>
        </div>
      )}

      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" onClick={rearm}
          className="btn btn-secondary min-h-[46px] flex-1 justify-center text-sm sm:text-base">
          <ScanLine size={18} /> Scan Next / Same Weight
        </button>
      </div>

      <div className="mt-3 border-t border-slate-200 pt-3">
        <label htmlFor="scan-manual" className="mb-1 flex items-center gap-1.5 text-xs font-medium text-slate-600">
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
            className="input min-h-[46px] flex-1 text-base"
          />
          <button type="button" onClick={submitManual}
            className="btn btn-primary min-h-[46px] px-5 text-sm sm:text-base">
            Add
          </button>
        </div>
      </div>

      <p className="mt-2 text-xs text-slate-500">
        {accepted} box{accepted === 1 ? '' : 'es'} added
        {rejected > 0 && <> · {rejected} rejected</>} · camera stays on for continuous scanning.
      </p>
    </div>
  )
}
