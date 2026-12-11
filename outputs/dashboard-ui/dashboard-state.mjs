const SYNC_AGE_SECONDS = { stale: 3600, veryStale: 86400 };
export const RAIL_BUBBLE_PX = 48;

export function syncAgeState(last, now = Date.now() / 1000) {
  if (!Number.isFinite(last) || last <= 0) return 'unknown';
  const age = now - last;
  if (age > SYNC_AGE_SECONDS.veryStale) return 'very-stale';
  if (age > SYNC_AGE_SECONDS.stale) return 'stale';
  return 'fresh';
}

export function navigationMode({override, width, height, right, left}) {
  if (override === 'right' || override === 'bottom') return override;
  const portrait = height > width;
  if (portrait && right >= RAIL_BUBBLE_PX && right > left) return 'right';
  const notchedLandscape = !portrait && height <= 500 && Math.max(left, right) > 0;
  return width < 700 || notchedLandscape ? 'bottom' : 'sidebar';
}
