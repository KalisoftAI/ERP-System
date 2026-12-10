import test from 'node:test'
import assert from 'node:assert/strict'
import {
  previewSummary, isApprovable, approvableIds, previewRowById,
  resultSummary, failureRows, approvalBody,
} from './recalculationPreview.js'

const preview = {
  setting_id: 47,
  setting_revision: '2026-12-09T11:00:00',
  read_only: true,
  total_checked: 3,
  eligible_count: 1,
  manual_review_count: 1,
  excluded_count: 1,
  total_expected_net: 18.8,
  rows: [
    { record_id: 10, status: 'ELIGIBLE', reason: 'eligible', proposed_tare: 1.2, expected_net_weight: 18.8 },
    { record_id: 11, status: 'MANUAL_REVIEW', reason: 'ambiguous_grade_type' },
    { record_id: 12, status: 'EXCLUDED', reason: 'inventory_movement_exists' },
  ],
}

test('preview summary exposes all five required numbers', () => {
  assert.deepEqual(previewSummary(preview), {
    totalChecked: 3, eligible: 1, manualReview: 1, excluded: 1, totalExpectedNet: 18.8,
  })
  assert.equal(previewSummary(null).totalChecked, 0)
})

test('only eligible rows may be approved', () => {
  assert.equal(isApprovable(preview.rows[0]), true)
  assert.equal(isApprovable(preview.rows[1]), false)
  assert.equal(isApprovable(preview.rows[2]), false)
  assert.deepEqual(approvableIds(preview), [10])
  assert.deepEqual(approvableIds(null), [])
})

test('individual rows can be inspected', () => {
  assert.equal(previewRowById(preview, 11).reason, 'ambiguous_grade_type')
  assert.equal(previewRowById(preview, 999), undefined)
})

test('result summary and individual failure reasons', () => {
  const result = {
    total_processed: 3, success_count: 1, failed_count: 1, skipped_count: 1,
    manual_review_required: 2,
    rows: [
      { record_id: 10, result: 'SUCCESS', reason: '' },
      { record_id: 11, result: 'FAILED', reason: 'inventory posting did not succeed' },
      { record_id: 12, result: 'SKIPPED', reason: 'setting_changed_after_preview' },
    ],
  }
  assert.deepEqual(resultSummary(result), {
    processed: 3, success: 1, failed: 1, skipped: 1, manualReview: 2,
  })
  assert.deepEqual(failureRows(result).map((r) => r.reason), [
    'inventory posting did not succeed', 'setting_changed_after_preview',
  ])
})

test('approval body carries the preview revision for stale-preview protection', () => {
  assert.deepEqual(approvalBody(preview, [10]), {
    record_ids: [10], setting_id: 47, preview_revision: '2026-12-09T11:00:00',
  })
  assert.equal(approvalBody(null, []).setting_id, null)
})
