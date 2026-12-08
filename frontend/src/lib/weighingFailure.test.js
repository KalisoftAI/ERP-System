import test from 'node:test'
import assert from 'node:assert/strict'
import { friendlyFailure } from './weighingFailure.js'

test('product mapping error is NOT classified as a duplicate delivery', () => {
  const msg = "No existing product master found for 'STRETCH FILM - XL'. Map this printed name to the common Stretch Film item code in the Product master before weighing — machine transactions never create duplicate Stretch Film products."
  const hint = friendlyFailure(msg)
  assert.match(hint, /product master mapping missing/i)
  assert.doesNotMatch(hint, /duplicate transaction/i)
})

test('gross-below-tare is NOT classified as a missing tare setting', () => {
  const msg = "Gross weight 0.875 kg is below the configured tare weight 6.2 kg for size '500' / category REGULAR / grade HAND / core 8 mm"
  const hint = friendlyFailure(msg)
  assert.match(hint, /gross weight below tare/i)
  assert.match(hint, /do NOT change tare settings/i)
  assert.doesNotMatch(hint, /tare setting missing/i)
})

test('genuinely missing tare setting still tells the operator to configure it', () => {
  const msg = "No tare weight configured for size '500' / category MAXION / grade HAND / core 12 mm. Configure it under Tare Weight Settings or use Manual Tare."
  assert.match(friendlyFailure(msg), /tare setting missing/i)
})

test('box conflict is flagged as a possible false duplicate (batch/core)', () => {
  const msg = "Box number '18' is already recorded for 'STRETCH FIM - M' size '500 maxion' on 2026-12-07 (production record #418)"
  const hint = friendlyFailure(msg)
  assert.match(hint, /false duplicate/i)
  assert.doesNotMatch(hint, /duplicate transaction/i)
})

test('genuine duplicate delivery is still classified correctly', () => {
  assert.match(friendlyFailure("Duplicate transaction 'office-pc-bs44-abc' (already processed)"), /duplicate transaction/i)
  assert.match(friendlyFailure("Barcode 'B-1' is already recorded (production record #9)"), /duplicate barcode/i)
})

test('empty / unknown errors fall back safely', () => {
  assert.match(friendlyFailure(''), /no error captured/i)
  assert.match(friendlyFailure('something unexpected'), /requires manual review/i)
})
