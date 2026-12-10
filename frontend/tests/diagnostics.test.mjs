import { readFileSync } from 'node:fs'
import test from 'node:test'
import assert from 'node:assert/strict'

const source = readFileSync(new URL('../src/pages/MachineBridge.jsx', import.meta.url), 'utf8')

test('hardware diagnostics expose raw HEX in current reading and scan history', () => {
  assert.match(source, /Raw HEX/)
  assert.match(source, /lastFrame\?\.raw_hex/)
  assert.match(source, /frame\.raw_hex/)
  assert.match(source, /Raw Serial Frames/)
  assert.match(source, /COM port/)
  assert.match(source, /Scanner interface/)
})

test('machine bridge still polls status, frames and transactions', () => {
  assert.match(source, /\/production\/machine\/status/)
  assert.match(source, /\/production\/machine\/frames/)
  assert.match(source, /\/production\/machine\/transactions/)
})
