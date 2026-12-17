/**
 * Tela de login do PWA: autenticação por senha e por Google.
 *
 * Cada loja tem um link próprio (/pwa/loja/<db_key>). Quem chega por esse link
 * já entra na loja certa. Se existir uma única loja com PWA ativo, ela também é
 * escolhida automaticamente. A escolha manual só aparece quando há mais de uma.
 */
(function () {
  const MAX_TENTATIVAS_GOOGLE = 20;
  const CHAVE_EMPRESA = "plift_empresa_id";
  const CHAVE_LOJA = "plift_db_key";

  const form = document.getElementById("formLogin");
  const mensagem = document.getElementById("loginMsg");
  const googleSlot = document.getElementById("googleBtn");
  const linkCadastro = document.querySelector("a.signup");
  const params = new URLSearchParams(window.location.search);

  let lojas = [];
  let lojaAtual = null;

  function mostrarErro(texto) {
    if (!mensagem) {
      window.alert(texto);
      return;
    }
    mensagem.textContent = texto;
    mensagem.hidden = false;
  }

  function limparErro() {
    if (mensagem) {
      mensagem.textContent = "";
      mensagem.hidden = true;
    }
  }

  function guardarLoja(loja) {
    if (!loja) return;
    lojaAtual = loja;
    localStorage.setItem(CHAVE_EMPRESA, String(loja.id));
    localStorage.setItem(CHAVE_LOJA, loja.db_key || "");
  }

  function esquecerLoja() {
    lojaAtual = null;
    localStorage.removeItem(CHAVE_EMPRESA);
    localStorage.removeItem(CHAVE_LOJA);
  }

  function lojaSalva() {
    const id = parseInt(localStorage.getItem(CHAVE_EMPRESA) || "", 10);
    const dbKey = localStorage.getItem(CHAVE_LOJA) || "";
    if (!id && !dbKey) return null;
    return lojas.find((loja) => (
      dbKey ? loja.db_key === dbKey : loja.id === id
    )) || null;
  }

  async function carregarLojas() {
    try {
      const dados = await listarLojas();
      lojas = Array.isArray(dados.lojas) ? dados.lojas : [];
    } catch (erro) {
      lojas = [];
    }

    if (params.get("loja_indisponivel")) {
      esquecerLoja();
      mostrarErro("Esta loja não está disponível no momento.");
      return;
    }

    const link = (params.get("loja") || "").trim();
    if (link) {
      const loja = lojas.find((item) => item.db_key === link);
      if (loja) {
        guardarLoja(loja);
      } else {
        esquecerLoja();
        mostrarErro("Esta loja não está disponível no momento.");
      }
      return;
    }

    const salva = lojaSalva();
    if (salva) {
      lojaAtual = salva;
      return;
    }
    if (localStorage.getItem(CHAVE_EMPRESA) || localStorage.getItem(CHAVE_LOJA)) {
      // A loja que estava salva não está mais disponível.
      esquecerLoja();
    }
    if (lojas.length === 1) {
      guardarLoja(lojas[0]);
    }
  }

  function dbKeyDaGoogle() {
    if (!lojaAtual) return "";
    return lojas.some((loja) => loja.id === lojaAtual.id) ? lojaAtual.db_key : "";
  }

  async function concluir(resposta) {
    salvarCliente(resposta.cliente);
    const incompleto = resposta.cliente && resposta.cliente.perfil_completo === false;
    const loja = lojaAtual || (lojas.length === 1 ? lojas[0] : null);
    if (!loja) {
      window.location.href = incompleto
        ? "/pwa/completar-cadastro.html"
        : "/pwa/lojas.html";
      return;
    }
    if (typeof definirEmpresa === "function") {
      try {
        await definirEmpresa(loja.id, loja.db_key);
      } catch (erro) {
        esquecerLoja();
        mostrarErro(erro.message || "Não foi possível selecionar a loja.");
        return;
      }
    } else {
      console.warn("definirEmpresa indisponível (api.js não carregado).");
    }
    guardarLoja(loja);
    window.location.href = incompleto
      ? "/pwa/completar-cadastro.html"
      : "/pwa/catalogo.html";
  }

  async function entrarComSenha(evento) {
    evento.preventDefault();
    limparErro();
    const email = document.getElementById("loginEmail").value.trim();
    const senha = document.getElementById("loginSenha").value;
    const botao = form.querySelector('button[type="submit"]');
    if (botao) botao.disabled = true;
    try {
      await concluir(await loginCliente(email, senha));
    } catch (erro) {
      mostrarErro(erro.message || "Não foi possível entrar.");
    } finally {
      if (botao) botao.disabled = false;
    }
  }

  async function entrarComGoogle(resposta) {
    limparErro();
    try {
      await concluir(await loginGoogle(resposta.credential, dbKeyDaGoogle()));
    } catch (erro) {
      mostrarErro(erro.message || "Não foi possível entrar com o Google.");
    }
  }

  function ocultarGoogle() {
    const divisor = document.querySelector(".or-divider");
    if (divisor) divisor.hidden = true;
    if (googleSlot) googleSlot.hidden = true;
  }

  function iniciarGoogle(tentativa) {
    const config = window.PLIFT_CONFIG || {};
    if (!googleSlot) return;
    if (!config.googleClientId) {
      ocultarGoogle();
      return;
    }
    if (!(window.google && google.accounts && google.accounts.id)) {
      if (tentativa >= MAX_TENTATIVAS_GOOGLE) {
        ocultarGoogle();
        return;
      }
      window.setTimeout(() => iniciarGoogle(tentativa + 1), 300);
      return;
    }
    google.accounts.id.initialize({
      client_id: config.googleClientId,
      callback: entrarComGoogle,
    });
    const largura = googleSlot.parentElement
      ? googleSlot.parentElement.clientWidth || 320
      : 320;
    google.accounts.id.renderButton(googleSlot, {
      type: "standard",
      theme: "filled_black",
      size: "large",
      text: "continue_with",
      shape: "pill",
      logo_alignment: "center",
      width: Math.max(240, Math.min(360, largura)),
    });
  }

  function atualizarLinkCadastro() {
    if (!linkCadastro) return;
    const destino = new URL("/pwa/cadastro.html", window.location.origin);
    const loja = (params.get("loja") || "").trim() || (lojaAtual && lojaAtual.db_key) || "";
    if (loja) destino.searchParams.set("loja", loja);
    linkCadastro.href = destino.toString();
  }

  function aplicarCadastroConcluido() {
    if (params.get("cadastro") !== "ok") return;
    const email = (params.get("email") || "").trim();
    const campoEmail = document.getElementById("loginEmail");
    if (email && campoEmail && !campoEmail.value) campoEmail.value = email;
    mostrarErro("Cadastro realizado. Entre com seu e-mail e senha para continuar.");
  }

  if (form) form.addEventListener("submit", entrarComSenha);
  window.addEventListener("load", async () => {
    await carregarLojas();
    atualizarLinkCadastro();
    aplicarCadastroConcluido();
    iniciarGoogle(0);
  });
})();
