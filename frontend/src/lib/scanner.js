// Camera / audio tuning for the Packaging List barcode scanner.
// Pure helpers only — barcode parsing and weight calculations stay in packaging.js.

// ZXing's defaults are 500ms/500ms; the old scanner used 120ms/500ms.
export const SCAN_ATTEMPT_DELAY = 40
export const SCAN_SUCCESS_DELAY = 50
export const GATE_POLL_MS = 100

// Lower resolution cuts full-frame binarization cost without losing 1D detail.
export const SCAN_FRAME = {
  width: { ideal: 960, max: 1280 },
  height: { ideal: 540, max: 720 },
  frameRate: { ideal: 24, max: 30 },
}

export const prefersBackCamera = (label) => /back|rear|environment|outer|world/i.test(label || '')

/** Choose the rear camera deviceId when the browser exposes device labels. */
export function pickRearCameraId(devices) {
  const cams = (devices || []).filter((d) => d && d.kind === 'videoinput')
  const back = cams.find((d) => prefersBackCamera(d.label))
  return back?.deviceId || null
}

/** Human-readable guidance for camera permission / device failures. */
export function cameraErrorText(err) {
  const name = err?.name || ''
  if (name === 'NotAllowedError' || name === 'PermissionDeniedError') {
    return 'Camera permission was denied. Allow camera access in your browser settings, or enter the weight manually below.'
  }
  if (name === 'NotFoundError' || name === 'DevicesNotFoundError') {
    return 'No camera was found on this device. Enter the weight manually below.'
  }
  if (name === 'NotReadableError' || name === 'TrackStartError') {
    return 'The camera is busy in another app. Close it and try again, or enter the weight manually.'
  }
  if (name === 'OverconstrainedError') {
    return 'This camera does not support the requested mode. Enter the weight manually below.'
  }
  return 'Could not start the camera (HTTPS or localhost is required). Enter the weight manually below.'
}

// Two ascending tones, louder and longer than the old single 0.08-gain beep.
export const SOUND = {
  success: {
    gain: 0.22,
    notes: [
      { f: 880, at: 0, dur: 0.12 },
      { f: 1318.5, at: 0.10, dur: 0.16 },
    ],
  },
  error: { gain: 0.16, start: 240, end: 170, dur: 0.20 },
  vibrateSuccess: 70,
  vibrateError: [40, 50, 40],
}

/** Total audible length of the success chime in seconds. */
export const successChimeSeconds = () =>
  Math.max(...SOUND.success.notes.map((n) => n.at + n.dur))
