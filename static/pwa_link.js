/* Copia para a área de transferência o conteúdo de um campo (ex.: link do PWA). */
document.addEventListener("click", function (evento) {
  const botao = evento.target.closest("[data-copy-target]");
  if (!botao) return;
  const campo = document.getElementById(botao.getAttribute("data-copy-target"));
  if (!campo) return;

  const texto = campo.value || campo.textContent || "";
  const rotulo = botao.textContent;
  const confirmar = function () {
    botao.textContent = "Copiado!";
    window.setTimeout(function () { botao.textContent = rotulo; }, 1500);
  };
  const copiarSelecionando = function () {
    campo.focus();
    campo.select();
    try {
      document.execCommand("copy");
      confirmar();
    } catch (erro) {
      // Sem permissão de cópia: o texto fica selecionado para o usuário copiar.
    }
  };

  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(texto).then(confirmar).catch(copiarSelecionando);
    return;
  }
  copiarSelecionando();
});
