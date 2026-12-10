# Plift Sys

Aplicação web em **Python, Flask e Bootstrap**, para uma operação de varejo MEI. As rotinas são divididas em módulos Flask por domínio; os cálculos e validações que afetam estoque, pagamentos e caixa ficam no servidor.

## O que está incluído

- Administrador master, criação de empresas e provisionamento de uma base SQLite separada para cada empresa.
- Perfis `ADMIN`, `ADMIN_LOJA`, `LOJA` e `VENDEDOR`. O administrador master escolhe a empresa que quer administrar; a equipe de uma loja só consulta a própria empresa; o vendedor entra direto no PDV e não acessa as outras telas.
- Cadastros de produtos, clientes e fornecedores; preço, custo, SKU, estoque mínimo, ativação e ajustes auditáveis. Saldos, vendas por unidade e movimentos de estoque aceitam somente números inteiros, validados na tela, no servidor e no SQLite. O cliente aceita PF/PJ, documento, endereço e endereço de entrega.
- PDV com venda balcão, cliente opcional, desconto, dinheiro, Pix, débito/crédito, pagamentos divididos, controle de estoque e comprovante comercial não fiscal.
- Pedido impresso antes do pagamento, com código próprio, itens, desconto, cliente, vendedor e observações para separação/entrega. O pedido não movimenta estoque, pode ser reimpresso, cancelado com motivo ou convertido uma única vez em venda (também pelo checkout online). O botão **Gerar pedido e imprimir** envia o formulário do PDV direto para `/orders/new`; se a emissão for recusada, a tela volta preenchida com o motivo, sem gravar nada.
- Comprovantes de pedido e de venda com CNPJ/CPF, telefone e endereço da loja, vendedor, documento do cliente e endereço de entrega. Os dados da loja são preenchidos em **Dados da loja**.
- Histórico e filtro de vendas. O cancelamento pede motivo, devolve os itens ao estoque e registra a movimentação.
- Abertura e fechamento do caixa, fundo inicial, suprimentos, sangrias e contagem física no fechamento.
- Entradas e despesas, vencimentos e indicador anual de faturamento configurável para cada empresa.
- Dashboard, alertas de estoque baixo, produtos mais vendidos, contatos técnicos e endereço do Remotely.
- Senhas com hash, proteção CSRF, cookies HTTPOnly/SameSite, cabeçalhos de segurança e backup consistente dos arquivos SQLite.

## Requisitos

- Python 3.10 ou superior.
- Windows para execução local ou Linux para servidor. Não usa Docker.
- Bootstrap é carregado do CDN do jsDelivr, então as telas precisam de acesso à internet para carregar o estilo na primeira visita.

## Instalação local no Windows

Abra o PowerShell nesta pasta:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
flask --app app:create_app create-admin
python app.py
```

No comando `create-admin`, use um endereço como `admin@exemplo.com` e uma senha com pelo menos 12 caracteres. A senha é pedida duas vezes. Se algum campo estiver inválido, o sistema explica o motivo e pede novamente esse campo.

Se a política do PowerShell bloquear a ativação do ambiente virtual, chame os executáveis diretamente:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\flask.exe --app app:create_app create-admin
.\.venv\Scripts\python.exe app.py
```

Abra `http://127.0.0.1:8000`. A primeira tela é o login. Crie a empresa pelo menu de administrador e, se desejar, informe ali o primeiro usuário da loja. Guarde a senha inicial e depois crie usuários de loja/vendedores em **Usuários**.

## Servidor Linux sem Docker

O túnel Zero Trust pode apontar para o Gunicorn na interface local do servidor. O aplicativo escuta em `127.0.0.1`; não abra a porta publicamente.

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
flask --app app:create_app create-admin
COOKIE_SECURE=1 TRUSTED_HOSTS=seu-dominio.com,localhost,127.0.0.1 gunicorn --workers 2 --bind 127.0.0.1:8000 wsgi:app
```

Mantenha `instance/` em armazenamento persistente, com permissão de escrita apenas para a conta do serviço. Sem esse volume persistente, uma troca de máquina/container perderá os dados. Use o mecanismo de serviço do seu provedor para reiniciar Gunicorn e agendar `python scripts/backup.py`. Mantenha cópias dos backups fora do servidor.

`FLASK_SECRET_KEY` pode ser definido pelo ambiente do serviço. Se ficar vazio, a instalação cria uma chave aleatória em `instance/secret.key`; preserve esse arquivo ao fazer backup e restaurar os dados. Não compartilhe essa chave.

A chave configurada precisa ter pelo menos 32 bytes aleatórios. A pasta `instance/` inteira, incluindo bancos, chave e backups, fica excluída do Git; no Windows, mantenha suas permissões restritas à conta que executa o aplicativo. O backup SQLite não inclui `secret.key`: preserve essa chave separadamente, em local protegido.

Defina `TRUSTED_HOSTS` com os hosts autorizados, separados por vírgulas. O padrão aceita somente `localhost` e `127.0.0.1`. Ao publicar, inclua o domínio usado no navegador. `COOKIE_SECURE=1` exige HTTPS, ativa o cookie Secure e HSTS; para uso local em HTTP, use `COOKIE_SECURE=0`. O arquivo `.env.example` é uma referência; `python app.py` não carrega arquivos `.env` automaticamente.

As sessões são verificadas no banco em cada acesso, expiram em oito horas e são revogadas ao sair. Desativar um usuário ou sua empresa bloqueia as sessões existentes. O vendedor acessa o PDV e seus próprios comprovantes. O login bloqueia por quinze minutos após oito falhas por conta/endereço em dez minutos; há também limite por endereço para tentativas com vários e-mails. As mensagens não revelam a existência de contas.

## Verificação das correções

Execute `python -m unittest discover -s tests -v`. Os testes criam bancos de teste em diretórios temporários dentro de `tests/`, sem modificar os dados da loja. Cobrem CSRF, origem, host, sessões copiadas/revogadas/expiradas, perfis, isolamento entre empresas, limites de login, validação dos valores e vendas, baixa de estoque, comprovante e backup.

O botão de impressão usa um arquivo JavaScript local permitido pela política CSP. Na impressão, o comprovante usa fundo branco, texto preto e oculta menus, mensagens e botões. Bootstrap é carregado com versão definida e verificação de integridade SRI. Os arquivos `pos.js` e `receipt.js` são referenciados com `?v=<data de modificação>`, para o navegador descartar a versão antiga logo após cada implantação.

Cada bloco do `pos.js` (cesta, pedido carregado, pagamentos, checkout online e envio) é inicializado de forma independente: uma falha em um recurso não desliga os demais. O botão **Finalizar venda** precisa continuar com `type="submit"` explícito, e o botão de pedido usa `formaction`/`formnovalidate`; há teste de regressão para isso.

## Estrutura para manutenção

```text
app.py / wsgi.py       Entradas de desenvolvimento e Gunicorn
app/__init__.py        Configuração e fábrica Flask
app/db.py              Esquemas master/empresa e conexões SQLite
app/security.py        CSRF e controle de sessão/perfil
app/services/          Autenticação, dinheiro e validação de unidades inteiras
app/auth.py            Login e encerramento de sessão
app/admin.py           Empresas e usuários
app/catalog.py         Produtos, clientes, fornecedores e estoque
app/sales.py           PDV, pagamentos, histórico e estornos
app/cash.py            Abertura, movimentos e fechamento de caixa
app/finance.py         Contas e faturamento
app/support.py         Técnicos e link do Remotely
templates/             Telas Jinja/Bootstrap
static/                Estilos e comportamento mínimo de tela do PDV
instance/              Bancos locais (não enviar ao Git)
scripts/backup.py      Backup SQLite consistente
```

Ao implementar uma regra de negócio nova, coloque sua validação no endpoint/serviço Flask e reforce invariantes críticas no SQLite. A tela pode recolher campos e mostrar uma prévia enviada pelo servidor, mas os valores submetidos nunca são tratados como confiáveis. Na inicialização, os bancos de empresas existentes recebem os gatilhos de validação; se houver saldo fracionário, o sistema cria uma cópia de segurança antes de arredondar cada saldo ao inteiro mais próximo e registra o ajuste em `system_events`. O histórico de vendas e movimentações permanece preservado.

## Dados e limites

O master guarda apenas empresas e identidades. Produtos, clientes, vendas, pagamentos, caixa, contas e contatos de suporte são gravados no banco próprio da empresa em `instance/companies/`. Os identificadores aleatórios dos bancos impedem que o nome da empresa vire um caminho de arquivo.

O sistema não emite NF-e/NFC-e, não se conecta a maquininha, banco, Pix automático, WhatsApp ou marketplace. O comprovante é comercial e não fiscal. O limite anual inicial é R$ 81.000,00 e pode ser configurado no cadastro da empresa. Segundo o [Ministério do Empreendedorismo, em setembro de 2026](https://www.gov.br/memp/pt-br/teto-do-mei), esse é o limite atualmente em vigor; os valores propostos para 2027 e 2028 ainda dependem da tramitação legislativa. Confira o limite da atividade e o valor vigente antes de usar o indicador como referência fiscal.

No primeiro uso de um banco, as tabelas são criadas automaticamente. Guarde o master e todos os arquivos de empresas juntos nos backups; restaurar só um deles deixa a lista de usuários e empresas inconsistente com os dados operacionais.
