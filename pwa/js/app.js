/**
 * Lógica compartilhada do PWA do Plift Sys.
 */

// ----- Formatação de moeda -----
function fmtCents(cents) {
  const v = (cents / 100).toFixed(2);
  return "R$ " + v.replace(".", ",");
}

// ----- Carrinho (localStorage) -----
const CARRINHO_KEY = "plift_carrinho";

function obterCarrinho() {
  const raw = localStorage.getItem(CARRINHO_KEY);
  return raw ? JSON.parse(raw) : [];
}

function salvarCarrinho(itens) {
  localStorage.setItem(CARRINHO_KEY, JSON.stringify(itens));
}

function adicionarAoCarrinho(produto, qty = 1) {
  const itens = obterCarrinho();
  const existente = itens.find((i) => i.produto_id === produto.id);
  if (existente) {
    existente.qty += qty;
  } else {
    itens.push({
      produto_id: produto.id,
      produto_nome: produto.nome,
      qty: qty,
      preco_unitario_cents: produto.preco_cents,
    });
  }
  salvarCarrinho(itens);
  atualizarBadgeCarrinho();
}

function removerDoCarrinho(produtoId) {
  const itens = obterCarrinho().filter((i) => i.produto_id !== produtoId);
  salvarCarrinho(itens);
  atualizarBadgeCarrinho();
}

function limparCarrinho() {
  salvarCarrinho([]);
  atualizarBadgeCarrinho();
}

function totalCarrinho() {
  return obterCarrinho().reduce(
    (acc, i) => acc + i.preco_unitario_cents * i.qty,
    0
  );
}

function itensCarrinhoParaAPI() {
  return obterCarrinho().map((i) => ({
    produto_id: i.produto_id,
    qty: i.qty,
  }));
}

// ----- Badge do carrinho -----
function atualizarBadgeCarrinho() {
  const totalItens = obterCarrinho().reduce((acc, i) => acc + i.qty, 0);
  const badges = document.querySelectorAll(".badge-carrinho");
  badges.forEach((b) => {
    b.textContent = totalItens;
    b.style.display = totalItens > 0 ? "inline-block" : "none";
  });
}

// ----- Utilitário de alerta -----
function mostrarAlerta(containerId, tipo, mensagem) {
  const container = document.getElementById(containerId);
  if (!container) return;
  container.innerHTML = `
    <div class="alert alert-${tipo}" role="alert">${mensagem}</div>
  `;
  setTimeout(() => {
    container.innerHTML = "";
  }, 5000);
}

function limparAlerta(containerId) {
  const container = document.getElementById(containerId);
  if (container) container.innerHTML = "";
}

// ----- Registro do Service Worker -----
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/pwa/sw.js").then(
      (reg) => console.log("SW registrado:", reg.scope),
      (err) => console.error("Erro ao registrar SW:", err)
    );
  });
}

// ----- Solicitar notificações push -----
async function solicitarNotificacoes() {
  if (!("Notification" in window)) return;
  if (Notification.permission === "granted") return;
  const perm = await Notification.requestPermission();
  return perm === "granted";
}
