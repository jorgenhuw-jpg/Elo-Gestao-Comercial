document.addEventListener('DOMContentLoaded', () => {
  const printButton = document.getElementById('printReceipt');
  if (printButton) {
    printButton.addEventListener('click', () => window.print());
  }
  const url = new URL(window.location.href);
  if (url.searchParams.get('print') === '1') {
    url.searchParams.delete('print');
    window.history.replaceState({}, '', url.pathname + url.search + url.hash);
    window.setTimeout(() => window.print(), 200);
  }
});
