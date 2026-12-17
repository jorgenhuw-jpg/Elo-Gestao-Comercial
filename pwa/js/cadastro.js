/**
 * Tela de criação de conta do PWA.
 *
 * O cadastro é completo (nome, e-mail, senha, CPF/CNPJ, telefone e endereço)
 * e permanece separado do login: depois de salvar, o cliente é levado à tela
 * de entrada para autenticar normalmente.
 */
(function () {
  const CHAVE_EMPRESA = "plift_empresa_id";
  const CHAVE_LOJA = "plift_db_key";

  const form = document.getElementById("formCadastro");
  const mensagem = document.getElementById("cadastroMsg");
  const botao = document.getElementById("btnCadastrar");
  const lojaInfo = document.getElementById("lojaInfo");
  const linkEntrar = document.getElementById("linkEntrar");

  const params = new URLSearchParams(window.location.search);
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

  function urlLogin() {
    const alvo = new URL("/pwa/login.html", window.location.origin);
    if (lojaAtual && lojaAtual.db_key) {
      alvo.searchParams.set("loja", lojaAtual.db_key);
    }
    if (linkEntrar) linkEntrar.href = alvo.toString();
    return alvo;
  }

  async function carregarLoja() {
    let lojas = [];
    try {
      const dados = await listarLojas();
      lojas = Array.isArray(dados.lojas) ? dados.lojas : [];
    } catch (erro) {
      lojas = [];
    }

    const DbKey = (params.get("loja") || "").trim();
    const salvoId = parseInt(localStorage.getItem(CHAVE_EMPRESA) || "", 10);
    const salvoKey = localStorage.getItem(CHAVE_LOJA) || "";

    if (DbKey) {
      lojaAtual = lojas.find((loja) => loja.db_key === DbKey) || null;
    } else if (salvoKey || salvoId) {
      lojaAtual = lojas.find((loja) => (
        salvoKey ? loja.db_key === salvoKey : loja.id === salvoId
      )) || null;
    } else if (lojas.length === 1) {
      lojaAtual = lojas[0];
    }

    if (lojaInfo) {
      if (lojaAtual) {
        lojaInfo.textContent = `Você está se cadastrando na loja ${lojaAtual.name}.`;
        lojaInfo.hidden = false;
      } else {
        lojaInfo.hidden = true;
      }
    }
    urlLogin();
  }

  function dbKeyDaLoja() {
    if (!lojaAtual || !lojaAtual.db_key) return "";
    return lojaAtual.db_key;
  }

  async function cadastrar(evento) {
    evento.preventDefault();
    limparErro();

    const nome = document.getElementById("cadastroNome").value.trim();
    const email = document.getElementById("cadastroEmail").value.trim();
    const senha = document.getElementById("cadastroSenha").value;
    const confirmacao = document.getElementById("cadastroSenhaConfirmacao").value;
    const cpf_cnpj = document.getElementById("cadastroDocumento").value.trim();
    const telefone = document.getElementById("cadastroTelefone").value.trim();
    const endereco_entrega = document.getElementById("cadastroEndereco").value.trim();
    const lgpd = document.getElementById("cadastroLgpd").checked;

    if (senha !== confirmacao) {
      mostrarErro("As senhas informadas não são iguais.");
      return;
    }
    if (!lgpd) {
      mostrarErro("Aceite os termos de uso e a política de privacidade para continuar.");
      return;
    }

    if (botao) botao.disabled = true;
    try {
      const resposta = await cadastroCliente({
        nome,
        email,
        senha,
        cpf_cnpj,
        telefone,
        endereco_entrega,
        db_key: dbKeyDaLoja(),
        lgpd_consent: lgpd,
      });

      const destino = urlLogin();
      destino.searchParams.set("cadastro", "ok");
      if (resposta.email || email) {
        destino.searchParams.set("email", resposta.email || email);
      }
      window.location.href = destino.toString();
    } catch (erro) {
      mostrarErro(erro.message || "Não foi possível criar a conta.");
    } finally {
      if (botao) botao.disabled = false;
    }
  }

  if (form) form.addEventListener("submit", cadastrar);
  window.addEventListener("load", carregarLoja);
})();
