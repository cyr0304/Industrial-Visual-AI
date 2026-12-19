(() => {
  const key = 'iva-5340-theme';
  const root = document.documentElement;
  const apply = (value) => {
    const theme = value === 'dark' ? 'dark' : 'light';
    root.dataset.ivaTheme = theme;
    document.querySelectorAll('[data-iva-theme-choice]').forEach((button) => {
      button.setAttribute('aria-pressed', String(button.dataset.ivaThemeChoice === theme));
    });
  };
  try { apply(localStorage.getItem(key)); } catch { apply('light'); }
  addEventListener('storage', (event) => {
    if (event.key === key || event.key === null) apply(event.newValue);
  });
  document.addEventListener('DOMContentLoaded', () => {
    apply(root.dataset.ivaTheme);
    document.querySelectorAll('[data-iva-theme-choice]').forEach((button) => {
      button.addEventListener('click', () => {
        const theme = button.dataset.ivaThemeChoice;
        apply(theme);
        try { localStorage.setItem(key, theme); } catch { /* keep the current page usable */ }
      });
    });
  }, { once: true });
})();
