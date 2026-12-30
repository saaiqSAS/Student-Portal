(() => {
  const button = document.getElementById('theme-toggle');
  if (!button) return;
  const root = document.documentElement;
  function update() {
    const dark = root.dataset.theme === 'dark';
    button.setAttribute('aria-pressed', String(dark));
    button.setAttribute('aria-label', dark ? 'Switch to light theme' : 'Switch to dark theme');
    button.querySelector('.theme-icon').textContent = dark ? '☀' : '☾';
    button.querySelector('.theme-label').textContent = dark ? 'Light mode' : 'Dark mode';
  }
  button.addEventListener('click', () => {
    root.dataset.theme = root.dataset.theme === 'dark' ? 'light' : 'dark';
    try { localStorage.setItem('portal-theme', root.dataset.theme); } catch (e) {}
    update();
  });
  update();
})();
