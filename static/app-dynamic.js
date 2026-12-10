/* Aplica valores dinâmicos sem usar atributos style inline, mantendo a CSP sem 'unsafe-inline'. */
document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('[data-width]').forEach((el) => { el.style.width = el.dataset.width + '%'; });
  document.querySelectorAll('[data-height]').forEach((el) => { el.style.height = el.dataset.height + '%'; });
});
