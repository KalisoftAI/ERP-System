// Pure, testable classification of a raw weighing-transaction error message.
// Kept free of JSX/React so it can be unit-tested with node:test.
const FALLBACK = 'Requires manual review — see the error details.'

export function friendlyFailure(msg) {
  const s = String(msg || '').toLowerCase()
  if (!s) return 'No error captured — review the raw payload.'

  // Product-master mapping errors contain the word "duplicate" only in the
  // phrase "never create duplicate Stretch Film products". They are NOT
  // duplicate deliveries, so this must be checked before any duplicate rule.
  if (s.includes('no existing product master') || s.includes('map this printed name')) {
    return 'Product master mapping missing — map the printed Stretch Film name to the common Product ID before retry.'
  }

  // Here a tare SETTING was actually found and applied; the machine gross
  // weight is implausibly small. Never advise changing tare settings.
  if (s.includes('below the configured tare') || s.includes('below tare')) {
    return 'Gross weight below tare — re-weigh / verify the machine payload. Do NOT change tare settings.'
  }

  if (s.includes('no tare weight configured') || s.includes('tare setting missing')) {
    return 'Tare setting missing — configure Tare Weight, then retry.'
  }
  if (s.includes('grade type is ambiguous') || s.includes('ambiguous grade')) {
    return 'Ambiguous grade — manual grade/tare review required.'
  }
  if (s.includes('box number') && s.includes('already recorded')) {
    return 'Box number conflicts with an existing record — check batch / core size; may be a false duplicate.'
  }
  if (s.includes('barcode') && s.includes('already recorded')) {
    return 'Duplicate barcode — already received.'
  }
  if (s.includes('duplicate transaction') || s.includes('duplicate delivery')) {
    return 'Duplicate transaction — already received.'
  }
  if (s.includes('barcode') || s.includes('box')) return 'Box / barcode validation failed.'
  if (s.includes('product') || s.includes('plu')) return 'Product / PLU could not be matched.'
  if (s.includes('weight') || s.includes('gross')) return 'Weight value invalid or missing.'
  if (s.includes('parse') || s.includes('frame') || s.includes('serial')) {
    return 'Malformed machine frame — check serial/TCP settings.'
  }
  return FALLBACK
}
