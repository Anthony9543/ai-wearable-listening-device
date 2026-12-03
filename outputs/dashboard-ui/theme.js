(() => {
  const media = matchMedia('(prefers-color-scheme: dark)');
  function preference() {
    try { return localStorage.getItem('wearable-theme') || 'system'; } catch { return 'system'; }
  }
  function apply(value = preference()) {
    const mode = value === 'dark' || value === 'light' ? value : media.matches ? 'dark' : 'light';
    document.documentElement.dataset.theme = mode;
  }
  apply();
  try { document.documentElement.dataset.rail = localStorage.getItem('wearable-rail') || 'full'; } catch {}
  media.addEventListener('change', () => { if (preference() === 'system') apply(); });
  window.wearableTheme = {
    preference,
    set(value) {
      try { localStorage.setItem('wearable-theme', value); } catch {}
      apply(value);
    },
    media
  };
})();
