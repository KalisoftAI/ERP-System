import test from 'node:test'
import assert from 'node:assert/strict'
import { sortPackagingLines } from './packaging.js'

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
