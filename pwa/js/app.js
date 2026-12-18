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
const EDICAO_PEDIDO_KEY = "plift_pedido_em_edicao";

function escapeHtml(valor) {
  return String(valor ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[char]));
}

// Itens com complementos diferentes nunca são somados na mesma linha.
function chaveItem(produtoId, opcoes = []) {
  const ids = opcoes.map((o) => Number(o.id)).filter(Number.isFinite).sort((a, b) => a - b);
  return `${produtoId}|${ids.join(",")}`;
}

function normalizarItem(item) {
  const opcoes = Array.isArray(item.opcoes) ? item.opcoes : [];
  return { ...item, opcoes, chave: item.chave || chaveItem(item.produto_id, opcoes) };
}

function obterCarrinho() {
  const raw = localStorage.getItem(CARRINHO_KEY);
  if (!raw) return [];
  try {
    const itens = JSON.parse(raw);
    return Array.isArray(itens) ? itens.map(normalizarItem) : [];
  } catch (err) {
    return [];
  }
}

function salvarCarrinho(itens) {
  localStorage.setItem(CARRINHO_KEY, JSON.stringify(itens));
}

function adicionarAoCarrinho(produto, qty = 1, opcoes = []) {
  const itens = obterCarrinho();
  const escolhidas = opcoes.map((o) => ({
    id: Number(o.id),
    nome: o.nome || "",
    grupo: o.grupo || "",
  }));
  const chave = chaveItem(produto.id, escolhidas);
  const existente = itens.find((i) => i.chave === chave);
  if (existente) {
    existente.qty += qty;
  } else {
    itens.push({
      chave: chave,
      produto_id: produto.id,
      produto_nome: produto.nome,
      qty: qty,
      preco_unitario_cents: produto.preco_cents,
      opcoes: escolhidas,
    });
  }
  salvarCarrinho(itens);
  atualizarBadgeCarrinho();
}

function removerDoCarrinho(chave) {
  salvarCarrinho(obterCarrinho().filter((i) => i.chave !== chave));
  atualizarBadgeCarrinho();
}

function alterarQuantidadeItem(chave, delta) {
  const itens = obterCarrinho();
  const item = itens.find((i) => i.chave === chave);
  if (!item) return;
  item.qty += delta;
  if (item.qty <= 0) {
    removerDoCarrinho(chave);
    return;
  }
  salvarCarrinho(itens);
  atualizarBadgeCarrinho();
}

function definirQuantidadeItem(chave, qty) {
  const quantidade = Math.floor(Number(qty));
  if (!Number.isFinite(quantidade) || quantidade < 1) return;
  const itens = obterCarrinho();
  const item = itens.find((i) => i.chave === chave);
  if (!item) return;
  item.qty = quantidade;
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
    opcoes: i.opcoes.map((o) => o.id),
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
  // O botão "Ir para o carrinho" só aparece quando há itens selecionados.
  const botoesCarrinho = document.querySelectorAll(".btn-cart");
  botoesCarrinho.forEach((b) => {
    b.style.display = totalItens > 0 ? "block" : "none";
  });
}

// ----- Edição de pedido pendente -----
function salvarEdicaoPedido(pedido) {
  localStorage.setItem(EDICAO_PEDIDO_KEY, JSON.stringify(pedido));
}

function obterEdicaoPedido() {
  const raw = localStorage.getItem(EDICAO_PEDIDO_KEY);
  if (!raw) return null;
  try {
    return JSON.parse(raw);
  } catch (err) {
    return null;
  }
}

function limparEdicaoPedido() {
  localStorage.removeItem(EDICAO_PEDIDO_KEY);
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

// ----- Cadastro obrigatório -----
function exigirCadastroCompleto() {
  const cliente = obterCliente();
  if (cliente && cliente.perfil_completo === false) {
    window.location.href = "/pwa/completar-cadastro.html";
    return false;
  }
  return true;
}

function destinoDepoisDoCadastro() {
  return localStorage.getItem("plift_empresa_id")
    ? "/pwa/catalogo.html"
    : "/pwa/lojas.html";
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
