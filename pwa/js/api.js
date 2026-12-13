/**
 * Cliente de API para o PWA do Plift Sys.
 * Consome os endpoints do backend Flask em /api/cliente/
 */
const API_BASE = window.API_BASE || ""; // mesmo domínio ou configurável

async function apiRequest(path, options = {}) {
  const headers = {
    "Content-Type": "application/json",
    ...options.headers,
  };
  const response = await fetch(`${API_BASE}/api/cliente${path}`, {
    ...options,
    headers,
    credentials: "include", // envia cookies de sessão
  });
  const data = await response.json();
  if (!response.ok) {
    const err = new Error(data.erro || "Erro na requisição");
    err.status = response.status;
    err.data = data;
    throw err;
  }
  return data;
}

// ----- Autenticação -----
async function cadastroCliente(dados) {
  return apiRequest("/cadastro", {
    method: "POST",
    body: JSON.stringify(dados),
  });
}

async function loginCliente(email, senha) {
  return apiRequest("/login", {
    method: "POST",
    body: JSON.stringify({ email, senha }),
  });
}

async function logoutCliente() {
  return apiRequest("/logout", { method: "POST" });
}

async function estaLogado() {
  try {
    // Tenta listar pedidos; se der 401, não está logado
    await apiRequest("/pedidos");
    return true;
  } catch (e) {
    return e.status === 401 ? false : Promise.reject(e);
  }
}

// ----- Lojas -----
async function listarLojas() {
  return apiRequest("/lojas");
}

// ----- Produtos -----
async function listarProdutos(empresaId) {
  return apiRequest(`/produtos?empresa_id=${encodeURIComponent(empresaId)}`);
}

// ----- Pedidos -----
async function criarPedido(itens, formaPagamento, endereco, observacoes = "") {
  return apiRequest("/pedidos", {
    method: "POST",
    body: JSON.stringify({
      itens,
      forma_pagamento_prevista: formaPagamento,
      endereco_entrega: endereco,
      observacoes,
    }),
  });
}

async function listarMeusPedidos() {
  return apiRequest("/pedidos");
}

async function obterPedido(pedidoId) {
  return apiRequest(`/pedidos/${encodeURIComponent(pedidoId)}`);
}
