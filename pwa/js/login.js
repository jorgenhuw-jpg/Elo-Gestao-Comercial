/**
 * Tela de login do PWA: autenticação por senha e por Google.
 */
(function () {
  const MAX_TENTATIVAS_GOOGLE = 20;

  const form = document.getElementById("formLogin");
  const mensagem = document.getElementById("loginMsg");
  const googleSlot = document.getElementById("googleBtn");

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

  function destinoAposLogin() {
    return localStorage.getItem("plift_empresa_id")
      ? "/pwa/catalogo.html"
      : "/pwa/lojas.html";
  }

  function concluir(resposta) {
    salvarCliente(resposta.cliente);
    window.location.href = destinoAposLogin();
  }

  async function entrarComSenha(evento) {
    evento.preventDefault();
    limparErro();
    const email = document.getElementById("loginEmail").value.trim();
    const senha = document.getElementById("loginSenha").value;
    const botao = form.querySelector('button[type="submit"]');
    if (botao) botao.disabled = true;
    try {
      concluir(await loginCliente(email, senha));
    } catch (erro) {
      mostrarErro(erro.message || "Não foi possível entrar.");
    } finally {
      if (botao) botao.disabled = false;
    }
  }

  async function entrarComGoogle(resposta) {
    limparErro();
    try {
      concluir(await loginGoogle(
        resposta.credential,
        localStorage.getItem("plift_db_key") || ""
      ));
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

  if (form) form.addEventListener("submit", entrarComSenha);
  window.addEventListener("load", () => iniciarGoogle(0));
})();
