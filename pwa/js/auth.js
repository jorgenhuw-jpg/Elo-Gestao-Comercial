/**
 * Gerenciamento de autenticação do cliente no PWA.
 */
const TOKEN_KEY = "plift_customer";

function salvarCliente(cliente) {
  sessionStorage.setItem(TOKEN_KEY, JSON.stringify(cliente));
}

function obterCliente() {
  const raw = sessionStorage.getItem(TOKEN_KEY);
  return raw ? JSON.parse(raw) : null;
}

function limparCliente() {
  sessionStorage.removeItem(TOKEN_KEY);
}

function isLogado() {
  return obterCliente() !== null;
}
