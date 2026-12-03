// Return packaging-list rows in their printed serial order without mutating input.
export function sortPackagingLines(lines) {
  return [...(lines || [])].sort(
    (a, b) => (a.sr_no || 0) - (b.sr_no || 0) || (a.id || 0) - (b.id || 0)
  )
}
