// Pure helpers for the Tare Missing recalculation preview/approval UI.
// Kept DOM-free so they can be covered by the existing node:test harness.

export const ELIGIBLE = 'ELIGIBLE'
export const MANUAL_REVIEW = 'MANUAL_REVIEW'
export const EXCLUDED = 'EXCLUDED'

export function previewSummary(preview) {
  const p = preview || {}
  return {
    totalChecked: p.total_checked ?? 0,
    eligible: p.eligible_count ?? 0,
    manualReview: p.manual_review_count ?? 0,
    excluded: p.excluded_count ?? 0,
    totalExpectedNet: p.total_expected_net ?? 0,
  }
}

export function isApprovable(row) {
  return row?.status === ELIGIBLE
}

export function approvableIds(preview) {
  return (preview?.rows || []).filter(isApprovable).map((r) => r.record_id)
}

export function previewRowById(preview, id) {
  return (preview?.rows || []).find((r) => r.record_id === id)
}

export function resultSummary(result) {
  const r = result || {}
  return {
    processed: r.total_processed ?? 0,
    success: r.success_count ?? 0,
    failed: r.failed_count ?? 0,
    skipped: r.skipped_count ?? 0,
    manualReview: r.manual_review_required ?? 0,
  }
}

export function failureRows(result) {
  return (result?.rows || []).filter((r) => r.result === 'FAILED' || r.result === 'SKIPPED')
}

export function approvalBody(preview, recordIds) {
  return {
    record_ids: recordIds,
    setting_id: preview?.setting_id ?? null,
    preview_revision: preview?.setting_revision ?? null,
  }
}
