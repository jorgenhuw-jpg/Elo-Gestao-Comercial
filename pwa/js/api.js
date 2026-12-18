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
  const raw = await response.text();
  let data = {};
  if (raw) {
    try {
      data = JSON.parse(raw);
    } catch {
      data = { erro: raw.slice(0, 200) };
    }
  }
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

async function loginGoogle(credential, dbKey = "") {
  return apiRequest("/google", {
    method: "POST",
    body: JSON.stringify({ credential, db_key: dbKey }),
  });
}

async function logoutCliente() {
  return apiRequest("/logout", { method: "POST" });
}

// ----- Perfil do cliente -----
async function obterPerfil() {
  return apiRequest("/perfil");
}

async function atualizarPerfil(dados) {
  return apiRequest("/perfil", {
    method: "PUT",
    body: JSON.stringify(dados),
  });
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

async function definirEmpresa(empresaId, dbKey) {
  return apiRequest("/empresa", {
    method: "POST",
    body: JSON.stringify({ empresa_id: empresaId, db_key: dbKey || "" }),
  });
}

// ----- Produtos -----
async function listarProdutos(empresaId) {
  return apiRequest(`/produtos?empresa_id=${encodeURIComponent(empresaId)}`);
}

// ----- Pedidos -----
async function criarPedido(itens, formaPagamento, endereco, observacoes = "", cupomCodigo = "", cupomDescontoCents = 0, extras = {}) {
  return apiRequest("/pedidos", {
    method: "POST",
    body: JSON.stringify({
      itens,
      forma_pagamento_prevista: formaPagamento,
      endereco_entrega: endereco,
      observacoes,
      cupom_codigo: cupomCodigo,
      cupom_desconto_cents: cupomDescontoCents,
      tipo_consumo: extras.tipoConsumo || "ENTREGA",
      cliente_nome: extras.nome || "",
      cliente_telefone: extras.telefone || "",
    }),
  });
}

async function listarMeusPedidos() {
  return apiRequest("/pedidos");
}

async function obterPedido(pedidoId) {
  return apiRequest(`/pedidos/${encodeURIComponent(pedidoId)}`);
}

async function statusPagamento(pedidoId) {
  return apiRequest(`/pedidos/${encodeURIComponent(pedidoId)}/status-pagamento`);
}

async function validarCupom(codigo) {
  return apiRequest("/cupons/validar", {
    method: "POST",
    body: JSON.stringify({ codigo }),
  });
}

async function avaliacaoPedido(pedidoId, estrelas, comentario) {
  return apiRequest(`/pedidos/${encodeURIComponent(pedidoId)}/avaliacao`, {
    method: "POST",
    body: JSON.stringify({ estrelas, comentario }),
  });
}

async function recompraPedido(pedidoId) {
  return apiRequest(`/pedidos/${encodeURIComponent(pedidoId)}/recomprar`, {
    method: "POST",
  });
}

async function cancelarPedidoCliente(pedidoId) {
  return apiRequest(`/pedidos/${encodeURIComponent(pedidoId)}/cancelar`, {
    method: "POST",
  });
}

async function atualizarPedidoCliente(pedidoId, payload) {
  return apiRequest(`/pedidos/${encodeURIComponent(pedidoId)}`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}
