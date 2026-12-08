# Agente de Vagas

Busca vagas duas vezes por dia (07:00 e 18:00, horário de Brasília) no Google Jobs, que reúne InfoJobs, Gupy, LinkedIn, Catho e outros sites. A IA avalia o seu currículo e o seu nível, compara cada vaga com eles e manda um e-mail com as melhores. Tudo roda de graça no GitHub Actions.

**Página pública de vagas:** as vagas aprovadas também aparecem numa página aberta, com busca e filtros, para qualquer pessoa ver os links (pasta `docs/`, publicada pelo GitHub Pages).

## Quero usar também! (passo a passo)

1. Crie uma conta grátis no GitHub, se ainda não tiver.
2. Nesta página, clique no botão verde **Use this template** e depois em **Create a new repository**.
3. Dê um nome e clique em **Create repository**. O repositório pode ser **Public**: seus dados ficam protegidos (veja *Privacidade* abaixo).
4. Edite o `filtros.json` para escolher o que buscar.
5. Siga o **Guia dos Secrets** mais abaixo, com as **suas** chaves e o **seu** perfil.

Pronto. A partir daí, você recebe as vagas no seu e-mail duas vezes por dia.

## Privacidade: o que fica público e o que fica protegido

| Dado | Onde fica | Alguém consegue ler? |
|---|---|---|
| Chaves (SerpApi, Gemini, Gmail) | GitHub Secrets | **Não.** São criptografados e aparecem como `***` nos logs. |
| Seu perfil (resumo, preferências, estudos) | Secret `PERFIL` | **Não** |
| Seu currículo em PDF | `curriculo.pdf.enc`, **criptografado com AES** | **Não** sem a senha, que fica no Secret `CURRICULO_SENHA` |
| Seu e-mail | Secrets | **Não** |
| Memória de vagas vistas | `vagas_vistas.json`, só com códigos embaralhados (hash) | Não dá para saber quais vagas são |
| Logs das execuções | Aba Actions, que é pública em repositório público | Rodam em **modo discreto**: mostram só contagens, nada do seu perfil |
| Vagas aprovadas | `docs/vagas.json` e a página pública | **Sim, de propósito.** Mostra cargo, empresa, salário, resumo e link. Nunca mostra nota, motivo do match ou dados seus. |

O arquivo `perfil.txt` que está no repositório é **só um modelo** em branco. O seu perfil de verdade vai para o Secret `PERFIL`.

## Como a avaliação do currículo funciona

1. A cada execução, a IA lê o currículo, já descriptografado na memória do servidor, e o perfil, e define:
   - seu **nível**: estágio, júnior, pleno, sênior, especialista ou gestão;
   - sua área, seus pontos fortes e suas lacunas;
   - os **cargos sugeridos** para buscar.
2. Para cada vaga, a IA cruza o nível pedido com o seu nível, além das tecnologias, do local e do que você está estudando.
3. Para ver como a IA te classificou, rode o programa no seu computador (veja *Testar no computador*) e abra o arquivo `avaliacao_curriculo.json`, que é criado lá e nunca vai para o GitHub.

## Filtros (`filtros.json`)

| Campo | O que faz | Exemplo |
|---|---|---|
| `usar_curriculo_na_busca` | `true` = também busca os cargos que a IA tirou do seu currículo. `false` = busca só a lista `termos_busca`, para ver vagas além do seu cargo atual. | `false` |
| `termos_busca` | Cargos a pesquisar. Se houver mais buscas que o limite, o robô faz **rodízio**: a cada execução pesquisa o próximo grupo, sem gastar mais da cota. Se ficar vazio `[]`, usa os cargos sugeridos pela IA. | `["Analista de Dados"]` |
| `fontes` | Onde buscar. `gupy` é **grátis e sem chave** (até 50 vagas por cargo). `google` usa a SerpApi e só funciona se o Secret `SERPAPI_KEY` existir. | `["gupy", "google"]` |
| `estados_gupy` | Estados pesquisados na Gupy. `"Brasil"` (ou `[]`) = país todo. Ex.: SP com prioridade e o resto do país também. | `["São Paulo", "Brasil"]` |
| `incluir_remoto` | Também busca vagas 100% remotas de qualquer lugar. | `true` |
| `max_vagas_resumo_simples` | A IA (Gemini) resume até `max_vagas_analisadas` vagas; as que passarem disso entram na página com um resumo automático tirado do anúncio, até este limite. | `120` |
| `localizacoes` | Só para o Google (SerpApi): cada termo é combinado com cada local | `["Campinas SP", "remoto"]` |
| `nota_minima` | Nota mínima para a vaga ir para o e-mail e para a página | `75` |
| `niveis_aceitos` | `"auto"` aceita o seu nível e o nível acima. Também pode ser uma lista fixa. | `["junior", "pleno"]` |
| `modelos_trabalho_aceitos` | Quais modelos de trabalho aceitar | `["remoto", "hibrido"]` |
| `max_dias_publicacao` | Ignora vagas mais antigas que isso (0 = qualquer data) | `7` |
| `palavras_excluidas_no_titulo` | Descarta a vaga antes da IA, sem gastar cota | `["estágio", "vendas"]` |
| `empresas_excluidas` | Empresas que você não quer ver | `["Empresa X"]` |
| `limite_buscas_por_execucao` | Protege a cota mensal da SerpApi | `4` |
| `paginas_por_busca` | Cada página traz cerca de 10 vagas e gasta 1 busca | `1` |
| `max_vagas_analisadas` | Protege a cota diária do Gemini | `25` |

> Atenção: o `filtros.json` é público. Ele mostra quais cargos e cidades você busca. Se não quiser expor isso, deixe `termos_busca` vazio para a IA escolher pelo seu currículo, que é secreto.

**Conta da SerpApi:** buscas por execução × 2 execuções por dia × 30 dias. Com `limite_buscas_por_execucao = 4`, são **240 buscas por mês**. Veja o limite do seu plano gratuito em <https://serpapi.com/dashboard>.

## Guia dos Secrets (5 passos)

1. **Pegue as chaves:**
   - **SerpApi:** crie uma conta em <https://serpapi.com>, abra o *Dashboard* e copie a *Private API Key*.
   - **Gemini:** em <https://aistudio.google.com/apikey>, clique em *Create API key* e copie a chave.
   - **Senha de app do Gmail:** ative a verificação em duas etapas na sua Conta Google, abra <https://myaccount.google.com/apppasswords>, crie uma senha chamada "Agente de Vagas" e copie as 16 letras.
2. **Currículo em PDF (opcional):** no seu computador, coloque o arquivo `curriculo.pdf` na pasta do projeto e rode `python cofre.py`. Ele cria o `curriculo.pdf.enc` (criptografado) e mostra uma **senha**. Envie **só** o `.enc` para o GitHub, em **Add file → Upload files**.
3. **No GitHub, abra o repositório** e vá em **Settings → Secrets and variables → Actions → New repository secret**. Crie um secret por vez, com estes nomes exatos:

   | Name | Secret |
   |---|---|
   | `SERPAPI_KEY` | (opcional) chave da SerpApi, para buscar também no Google. Sem ela, o agente busca só na Gupy, de graça |
   | `GEMINI_API_KEY` | chave do Google AI Studio |
   | `GMAIL_USER` | seu Gmail (ex.: `voce@gmail.com`) |
   | `GMAIL_APP_PASSWORD` | as 16 letras da senha de app |
   | `EMAIL_DESTINO` | e-mail que vai receber as vagas. Para mais de um, separe por vírgula. |
   | `PERFIL` | Cole o modelo do `perfil.txt` **preenchido com os seus dados** |
   | `CURRICULO_SENHA` | A senha mostrada pelo `cofre.py`. Só é necessário se você fez o passo 2. |
4. **Libere a escrita e a página:**
   - Em **Settings → Actions → General → Workflow permissions**, marque **Read and write permissions** e clique em **Save**.
   - Em **Settings → Pages**, escolha *Deploy from a branch*, depois **main** e **/docs**, e clique em **Save**.
5. **Teste:** abra a aba **Actions**, escolha **Agente de Vagas**, clique em **Run workflow** e veja o log. Se aparecer "E-mail enviado", deu certo. Se aparecer "Nenhuma vaga nova aprovada", também funcionou: só não havia vaga com nota suficiente.

## Testar no seu computador (opcional)

```powershell
pip install -r requirements.txt
$env:SERPAPI_KEY="..."; $env:GEMINI_API_KEY="..."; $env:DRY_RUN="1"
python buscar_vagas.py
```

- O perfil pode ficar no arquivo `perfil_pessoal.txt`, que **nunca** vai para o GitHub.
- Com `DRY_RUN=1`, o programa mostra as vagas na tela, não envia e-mail e não altera nada.

## Observações

- O GitHub pode atrasar execuções agendadas em alguns minutos nos horários de pico.
- O GitHub pausa agendamentos de repositórios sem atividade por 60 dias. Os commits automáticos normalmente evitam isso.
- Para recomeçar do zero e receber de novo vagas que já foram vistas, troque o conteúdo de `vagas_vistas.json` por `[]`.
