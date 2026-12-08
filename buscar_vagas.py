"""
Agente automático de busca e triagem de vagas de emprego.

Fluxo de cada execução:
  1. AVALIA O CURRÍCULO (curriculo.pdf e/ou perfil.txt) com o Gemini: nível
     (estágio/júnior/pleno/sênior...), área, pontos fortes, lacunas e cargos
     sugeridos. O resultado fica salvo em avaliacao_curriculo.json e só é
     refeito quando você troca o currículo (economiza cota).
  2. BUSCA vagas no Google Jobs via SerpApi (agrega InfoJobs, Gupy, LinkedIn,
     Catho, sites de empresas...) usando os filtros de filtros.json.
  3. FILTRA antes da IA (grátis): vagas já vistas, palavras/empresas excluídas,
     vagas antigas demais.
  4. CRUZA cada vaga nova com o currículo avaliado (Gemini + Structured Outputs)
     e dá nota de 0 a 100. Depois aplica os filtros de nível e modelo de trabalho.
  5. ENVIA um único e-mail (Gmail SMTP) com as vagas aprovadas.
  6. ATUALIZA vagas_vistas.json (o GitHub Actions faz o commit).

Onde ajustar:
  - Cargos, cidades, nota mínima, nível, modelo de trabalho etc.: filtros.json
  - Seu currículo: curriculo.pdf (opcional) + perfil.txt

Variáveis de ambiente (no GitHub ficam em Settings > Secrets and variables > Actions):
  SERPAPI_KEY, GEMINI_API_KEY, GMAIL_USER, GMAIL_APP_PASSWORD, EMAIL_DESTINO
  PERFIL            -> texto do seu perfil (fica secreto; o perfil.txt público é só modelo)
  CURRICULO_SENHA   -> senha do curriculo.pdf.enc (gerado pelo cofre.py)

PRIVACIDADE (repositório público):
  - Chaves, perfil e senha ficam em Secrets (criptografados, aparecem *** nos logs).
  - O currículo só entra no GitHub criptografado (curriculo.pdf.enc).
  - vagas_vistas.json guarda só códigos embaralhados (hash), não dados das vagas.
  - No GitHub Actions os logs são públicos: o modo discreto esconde nível/avaliação.
  - A página pública (docs/) mostra só dados das vagas, nunca nota ou motivo do match.

Opcional:
  DRY_RUN=1 -> roda tudo, mas mostra o e-mail na tela em vez de enviar e não
               altera vagas_vistas.json (para testar no computador).
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import smtplib
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from enum import Enum
from pathlib import Path

import requests
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, Field, ValidationError

# =============================================================================
# CONFIGURAÇÃO FIXA (o dia a dia se ajusta em filtros.json)
# =============================================================================

# Modelos do plano gratuito, em ordem de preferência. Se o Google aposentar um
# (erro 404), o agente passa sozinho para o próximo. O gemini-2.5-flash não está mais
# disponível para contas novas desde 2026; fica no fim para contas antigas.
MODELOS_GEMINI = [m for m in [os.environ.get("GEMINI_MODEL", "").strip(),
                              "gemini-3.5-flash-lite", "gemini-3.5-flash",
                              "gemini-2.5-flash"] if m]
PAUSA_ENTRE_CHAMADAS_IA = 7  # segundos; o plano gratuito limita pedidos por minuto

PASTA = Path(__file__).resolve().parent
ARQUIVO_FILTROS = PASTA / "filtros.json"
ARQUIVO_PERFIL_PESSOAL = PASTA / "perfil_pessoal.txt"   # local, fora do Git
ARQUIVO_PERFIL_MODELO = PASTA / "perfil.txt"            # modelo público
ARQUIVO_CURRICULO_PDF = PASTA / "curriculo.pdf"         # local, fora do Git
ARQUIVO_CURRICULO_CIFRADO = PASTA / "curriculo.pdf.enc" # vai para o Git
ARQUIVO_AVALIACAO = PASTA / "avaliacao_curriculo.json"  # local, fora do Git
ARQUIVO_VISTAS = PASTA / "vagas_vistas.json"
PASTA_PAGINA = PASTA / "docs"                           # página pública (GitHub Pages)
ARQUIVO_HISTORICO = PASTA_PAGINA / "vagas.json"
MAX_IDS_GUARDADOS = 5000
DIAS_NA_PAGINA = 30          # vagas ficam na página pública por este tempo
MAX_VAGAS_NA_PAGINA = 800

# Nos servidores do GitHub os logs de repositório público podem ser lidos por
# qualquer pessoa: o modo discreto não imprime nada sobre o seu perfil.
MODO_DISCRETO = os.environ.get("GITHUB_ACTIONS") == "true"
REPOSITORIO = os.environ.get("GITHUB_REPOSITORY", "local")

# Valores usados quando um campo não existe em filtros.json
FILTROS_PADRAO = {
    "usar_curriculo_na_busca": True,    # True = busca também os cargos que a IA tirou do currículo
    "termos_busca": [],                 # cargos extras; vazio + currículo ligado = só os da IA
    "fontes": ["gupy", "google"],      # gupy = grátis e sem chave; google = SerpApi (opcional)
    "estados_gupy": ["São Paulo"],      # estados pesquisados na Gupy; "Brasil" ou [] = país todo
    "incluir_remoto": True,             # também busca vagas 100% remotas de qualquer lugar
    "vagas_por_busca_gupy": 50,
    "max_vagas_resumo_simples": 120,    # vagas além da cota da IA entram com resumo automático
    "localizacoes": ["Brasil"],
    "nota_minima": 75,
    "niveis_aceitos": "auto",           # "auto" = seu nível + o nível acima
    "modelos_trabalho_aceitos": ["remoto", "hibrido", "presencial"],
    "max_dias_publicacao": 7,           # 0 = qualquer data
    "palavras_excluidas_no_titulo": [],
    "empresas_excluidas": [],
    "limite_buscas_por_execucao": 4,    # protege a cota mensal da SerpApi
    "paginas_por_busca": 1,
    "max_vagas_analisadas": 25,         # protege a cota diária do Gemini
}

# Domínios preferidos ao escolher o link de candidatura (ordem = prioridade)
DOMINIOS_PREFERIDOS = ["gupy.io", "infojobs.com.br", "linkedin.com", "catho.com.br",
                       "vagas.com.br", "indeed.com", "glassdoor.com"]

FUSO_BRASILIA = timezone(timedelta(hours=-3))
SERPAPI_URL = "https://serpapi.com/search.json"
GUPY_URLS = ["https://portal.gupy.io/api/job-search/jobs"]  # portal público de vagas da Gupy
PAUSA_ENTRE_BUSCAS_GUPY = 1.0  # segundos; educação com o site

SIGLAS_UF = {
    "acre": "AC", "alagoas": "AL", "amapa": "AP", "amazonas": "AM", "bahia": "BA", "ceara": "CE",
    "distrito federal": "DF", "espirito santo": "ES", "goias": "GO", "maranhao": "MA",
    "mato grosso": "MT", "mato grosso do sul": "MS", "minas gerais": "MG", "para": "PA",
    "paraiba": "PB", "parana": "PR", "pernambuco": "PE", "piaui": "PI", "rio de janeiro": "RJ",
    "rio grande do norte": "RN", "rio grande do sul": "RS", "rondonia": "RO", "roraima": "RR",
    "santa catarina": "SC", "sao paulo": "SP", "sergipe": "SE", "tocantins": "TO",
}
BENEFICIOS_CONHECIDOS = [
    ("vale transporte", "Vale-transporte"), ("vale refeicao", "Vale-refeição"),
    ("vale alimentacao", "Vale-alimentação"), ("assistencia medica", "Plano de saúde"),
    ("plano de saude", "Plano de saúde"), ("convenio medico", "Plano de saúde"),
    ("plano odontologico", "Plano odontológico"), ("assistencia odontologica", "Plano odontológico"),
    ("seguro de vida", "Seguro de vida"), ("participacao nos lucros", "PLR"), ("plr", "PLR"),
    ("gympass", "Gympass/Wellhub"), ("wellhub", "Gympass/Wellhub"), ("totalpass", "TotalPass"),
    ("auxilio creche", "Auxílio-creche"), ("day off", "Day off no aniversário"),
    ("home office", "Home office"), ("bolsa de estudo", "Bolsa de estudos"),
    ("cesta basica", "Cesta básica"), ("estacionamento", "Estacionamento"),
]


# =============================================================================
# SCHEMAS DE SAÍDA ESTRUTURADA (JSON Schema enviado ao Gemini)
# =============================================================================

class Nivel(str, Enum):
    estagio = "estagio"
    junior = "junior"
    pleno = "pleno"
    senior = "senior"
    especialista = "especialista"
    gestao = "gestao"
    nao_informado = "nao_informado"


ORDEM_NIVEIS = ["estagio", "junior", "pleno", "senior", "especialista", "gestao"]
NOMES_NIVEIS = {"estagio": "Estágio", "junior": "Júnior", "pleno": "Pleno", "senior": "Sênior",
                "especialista": "Especialista", "gestao": "Gestão", "nao_informado": "Não informado"}


class ModeloTrabalho(str, Enum):
    remoto = "remoto"
    hibrido = "hibrido"
    presencial = "presencial"
    nao_informado = "nao_informado"


class AvaliacaoCurriculo(BaseModel):
    nivel: Nivel = Field(description="Nível profissional atual do candidato.")
    justificativa_nivel: str = Field(description="Por que esse nível, em 1-2 frases.")
    anos_experiencia: int = Field(description="Anos de experiência relevante (estimativa).")
    area_principal: str = Field(description="Área de atuação principal.")
    habilidades_fortes: list[str] = Field(description="Principais competências comprovadas.")
    em_estudo: list[str] = Field(description="O que o candidato está estudando agora.")
    lacunas: list[str] = Field(description="Lacunas comuns para o nível/área desejados.")
    cargos_sugeridos: list[str] = Field(description="3 a 5 títulos de vaga, em português, como "
                                                    "aparecem em sites de emprego, para buscar.")
    resumo_para_triagem: str = Field(description="Resumo objetivo (até 10 linhas) do candidato "
                                                 "e do que procura, para comparar com vagas.")


class AnaliseVaga(BaseModel):
    score: int = Field(description="Compatibilidade de 0 a 100 entre a vaga e o candidato.")
    cargo: str = Field(description="Título da vaga.")
    empresa: str = Field(description="Nome da empresa contratante.")
    local_modelo: str = Field(description="Cidade/UF e modelo. Ex.: 'São Paulo/SP – Híbrido'.")
    modelo_trabalho: ModeloTrabalho = Field(description="Modelo de trabalho da vaga.")
    nivel_vaga: Nivel = Field(description="Nível exigido pela vaga.")
    salario: str = Field(description="Valor ou faixa salarial exatamente como no texto da vaga; "
                                     "se não constar, 'Não informado'.")
    beneficios: list[str] = Field(description="Benefícios citados na vaga; se nenhum, "
                                              "['Não informados'].")
    resumo_descricao: str = Field(description="Resumo direto, em até 4 linhas, das atividades e "
                                              "principais requisitos.")
    motivo_match: str = Field(description="Explicação curta de por que a vaga combina (ou não) com "
                                          "o currículo, o nível e os estudos.")
    link: str = Field(description="O melhor link de candidatura, copiado da lista fornecida.")


INSTRUCOES_CURRICULO = """Você é um recrutador técnico brasileiro experiente.
Avalie o currículo e o perfil do candidato e preencha todos os campos em português.
Para o nível, use o mercado brasileiro como referência: estágio (estudante), júnior
(até ~2-3 anos), pleno (~3-6 anos com autonomia), sênior (6+ anos, referência técnica),
especialista, gestão. Considere responsabilidades reais, não só o tempo.
Se o perfil disser explicitamente o nível ou os cargos desejados, respeite."""

INSTRUCOES_VAGA = """Você é um recrutador técnico brasileiro que faz triagem de vagas para um candidato.
Compare a VAGA com o CANDIDATO e preencha todos os campos em português.

Score (0 a 100):
- 90-100: encaixe quase perfeito em cargo, NÍVEL, tecnologias e local/modelo.
- 75-89: bom encaixe; faltam poucos requisitos, ou o que falta é exatamente o que o
  candidato está estudando (conte isso a favor).
- 50-74: encaixe parcial (nível um degrau diferente, várias lacunas, local ruim).
- 0-49: outra área, nível muito acima/abaixo ou algo que o perfil diz não querer.
Cruze o nível da vaga com o nível avaliado do candidato e diga no motivo_match se a
vaga é do nível dele, um passo de crescimento ou fora do alcance.

Regras:
- Não invente salário nem benefícios: use só o que está escrito na vaga.
- O campo "link" deve ser copiado de LINKS DE CANDIDATURA, preferindo o site da
  empresa ou plataformas como Gupy, InfoJobs, LinkedIn e Catho."""


# =============================================================================
# UTILITÁRIOS
# =============================================================================

def log(msg: str) -> None:
    print(f"[{datetime.now(FUSO_BRASILIA):%H:%M:%S}] {msg}", flush=True)


def log_privado(msg: str) -> None:
    """Só aparece no seu computador; nos logs públicos do GitHub fica oculto."""
    if not MODO_DISCRETO:
        log(msg)


def normalizar(texto: str) -> str:
    """Minúsculas, sem acentos e sem pontuação — para comparar textos."""
    texto = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", texto.lower()).strip()


def chave_vaga(vaga: dict) -> str:
    """Impressão digital cargo+empresa. O job_id do Google pode mudar conforme o termo
    buscado; esta chave evita receber a mesma vaga duas vezes por isso."""
    return embaralhar(f"{normalizar(vaga.get('title', ''))}|"
                      f"{normalizar(vaga.get('company_name', ''))}")


def embaralhar(texto: str) -> str:
    """Hash curto: permite reconhecer uma vaga sem guardar dados legíveis."""
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()[:20]


def id_vaga(vaga: dict) -> str:
    return embaralhar(vaga["job_id"]) if vaga.get("job_id") else ""


def link_seguro(url: str) -> bool:
    return url.startswith(("https://", "http://"))


def ler_env(nome: str, obrigatorio: bool = True) -> str:
    valor = os.environ.get(nome, "").strip()
    if obrigatorio and not valor:
        raise SystemExit(f"ERRO: variável de ambiente/secret '{nome}' não definida.")
    return valor


def carregar_filtros() -> dict:
    filtros = dict(FILTROS_PADRAO)
    if ARQUIVO_FILTROS.exists():
        try:
            dados = json.loads(ARQUIVO_FILTROS.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise SystemExit(f"ERRO: filtros.json está com erro de formatação "
                             f"(linha {e.lineno}, coluna {e.colno}): {e.msg}")
        filtros.update({k: v for k, v in dados.items() if not k.startswith("_")})
    filtros["modelos_trabalho_aceitos"] = [normalizar(m) for m in filtros["modelos_trabalho_aceitos"]]
    return filtros


def chamar_gemini(cliente: genai.Client, conteudo, instrucoes: str, schema: type[BaseModel]):
    """Chama o Gemini com saída estruturada, com novas tentativas em limite/erro."""
    config = types.GenerateContentConfig(system_instruction=instrucoes,
                                         response_mime_type="application/json",
                                         response_schema=schema, temperature=0.2)
    for tentativa in range(1, 4 + len(MODELOS_GEMINI)):
        try:
            resp = cliente.models.generate_content(model=MODELOS_GEMINI[0], contents=conteudo,
                                                   config=config)
            if isinstance(resp.parsed, schema):
                return resp.parsed
            return schema.model_validate_json(resp.text or "")
        except genai_errors.APIError as e:
            codigo = getattr(e, "code", None) or 0
            if codigo == 404 and len(MODELOS_GEMINI) > 1:
                log(f"    Modelo {MODELOS_GEMINI[0]} indisponível; trocando para "
                    f"{MODELOS_GEMINI[1]}.")
                MODELOS_GEMINI.pop(0)
                continue
            if codigo == 429 or codigo >= 500:
                espera = 30 * tentativa
                log(f"    Gemini ocupado/limite (HTTP {codigo}); nova tentativa em {espera}s…")
                time.sleep(espera)
                continue
            raise
        except ValidationError as e:
            log(f"    Resposta da IA fora do formato (tentativa {tentativa}): "
                f"{e.error_count()} erro(s)")
            time.sleep(3)
    raise CotaGeminiEsgotada("Gemini não respondeu corretamente após 3 tentativas.")


class CotaGeminiEsgotada(Exception):
    pass


# =============================================================================
# 1) AVALIAÇÃO DO CURRÍCULO (com cache)
# =============================================================================

def carregar_perfil() -> str:
    """Ordem: Secret PERFIL > perfil_pessoal.txt (local). O perfil.txt do repositório é
    só um modelo em branco e nunca é usado (atrapalharia a IA com [colchetes])."""
    if os.environ.get("PERFIL", "").strip():
        return os.environ["PERFIL"]
    if ARQUIVO_PERFIL_PESSOAL.exists() and ARQUIVO_PERFIL_PESSOAL.read_text(encoding="utf-8").strip():
        return ARQUIVO_PERFIL_PESSOAL.read_text(encoding="utf-8")
    log("Sem Secret PERFIL: a avaliação usa só o currículo em PDF.")
    return ""


def carregar_curriculo_pdf() -> bytes:
    """Usa o PDF local; se não houver, abre o curriculo.pdf.enc com CURRICULO_SENHA."""
    if ARQUIVO_CURRICULO_PDF.exists():
        return ARQUIVO_CURRICULO_PDF.read_bytes()
    if ARQUIVO_CURRICULO_CIFRADO.exists():
        senha = os.environ.get("CURRICULO_SENHA", "").strip()
        if not senha:
            log("AVISO: curriculo.pdf.enc existe, mas falta o Secret CURRICULO_SENHA.")
            return b""
        from cofre import decifrar
        try:
            return decifrar(ARQUIVO_CURRICULO_CIFRADO.read_bytes(), senha)
        except ValueError as e:
            log(f"AVISO: não abri o currículo criptografado: {e}")
    return b""


def avaliar_curriculo(cliente: genai.Client, perfil: str) -> AvaliacaoCurriculo:
    pdf = carregar_curriculo_pdf()
    if not perfil.strip() and not pdf:
        raise SystemExit("ERRO: cadastre o Secret PERFIL e/ou o currículo criptografado.")

    impressao = hashlib.sha256(perfil.encode() + pdf + INSTRUCOES_CURRICULO.encode()).hexdigest()
    if ARQUIVO_AVALIACAO.exists():
        try:
            cache = json.loads(ARQUIVO_AVALIACAO.read_text(encoding="utf-8"))
            if cache.get("impressao") == impressao:
                log("Currículo sem mudanças: usando a avaliação salva.")
                return AvaliacaoCurriculo.model_validate(cache["avaliacao"])
        except (json.JSONDecodeError, KeyError, ValidationError):
            pass

    log("Currículo novo ou alterado: avaliando nível e perfil com a IA…")
    conteudo: list = []
    if pdf:
        conteudo.append(types.Part.from_bytes(data=pdf, mime_type="application/pdf"))
    conteudo.append("PERFIL / PREFERÊNCIAS / O QUE ESTOU ESTUDANDO:\n" + (perfil or "(vazio)"))
    avaliacao = chamar_gemini(cliente, conteudo, INSTRUCOES_CURRICULO, AvaliacaoCurriculo)

    ARQUIVO_AVALIACAO.write_text(json.dumps({
        "impressao": impressao,
        "avaliado_em": datetime.now(FUSO_BRASILIA).isoformat(timespec="seconds"),
        "avaliacao": avaliacao.model_dump(mode="json"),
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return avaliacao


def niveis_aceitos(filtros: dict, avaliacao: AvaliacaoCurriculo) -> set[str]:
    """'auto' = nível do candidato + o nível acima (crescimento)."""
    config = filtros["niveis_aceitos"]
    if isinstance(config, list) and config:
        return {normalizar(n) for n in config} | {"nao_informado"}
    nivel = avaliacao.nivel.value
    if nivel not in ORDEM_NIVEIS:
        return set(ORDEM_NIVEIS) | {"nao_informado"}
    i = ORDEM_NIVEIS.index(nivel)
    return set(ORDEM_NIVEIS[i:i + 2]) | {"nao_informado"}


# =============================================================================
# MEMÓRIA DE VAGAS VISTAS
# =============================================================================

def carregar_vistas() -> dict:
    """job_ids e chaves ficam guardados só como hash (ninguém lê quais vagas são)."""
    vazio = {"repositorio": REPOSITORIO, "atualizado_em": None, "job_ids": [], "chaves": []}
    if not ARQUIVO_VISTAS.exists():
        return vazio
    try:
        dados = json.loads(ARQUIVO_VISTAS.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        log(f"AVISO: não consegui ler {ARQUIVO_VISTAS.name} ({e}). Começando do zero.")
        return vazio
    if isinstance(dados, list):  # formato simples: só a lista de IDs
        dados = {"job_ids": dados}
    # Quem copiou o projeto (template) começa com a memória limpa
    if dados.get("repositorio") not in (None, REPOSITORIO) and REPOSITORIO != "local":
        log("Memória veio de outro repositório (cópia do modelo): começando do zero.")
        return vazio
    return {**vazio, **dados, "repositorio": REPOSITORIO}


def salvar_vistas(vistas: dict) -> None:
    vistas["job_ids"] = vistas["job_ids"][-MAX_IDS_GUARDADOS:]
    vistas["chaves"] = vistas["chaves"][-MAX_IDS_GUARDADOS:]
    vistas["atualizado_em"] = datetime.now(FUSO_BRASILIA).isoformat(timespec="seconds")
    ARQUIVO_VISTAS.write_text(json.dumps(vistas, ensure_ascii=False, indent=2) + "\n",
                              encoding="utf-8")


def marcar_vista(vistas: dict, vaga: dict) -> None:
    jid = id_vaga(vaga)
    if jid and jid not in vistas["job_ids"]:
        vistas["job_ids"].append(jid)
    chave = chave_vaga(vaga)
    if chave not in vistas["chaves"]:
        vistas["chaves"].append(chave)


# =============================================================================
# 2) BUSCA (SerpApi – Google Jobs)
# =============================================================================

class SerpApiRecusou(Exception):
    pass


def buscar_vagas(api_key: str, consulta: str, paginas: int) -> list[dict]:
    vagas: list[dict] = []
    token = None
    for pagina in range(1, paginas + 1):
        params = {"engine": "google_jobs", "q": consulta, "gl": "br", "hl": "pt",
                  "api_key": api_key}
        if token:
            params["next_page_token"] = token
        try:
            resp = requests.get(SERPAPI_URL, params=params, timeout=60)
            dados = resp.json()
        except requests.RequestException as e:
            log(f"  ERRO de rede na SerpApi: {type(e).__name__}")
            break
        except ValueError:
            log(f"  ERRO: resposta inválida da SerpApi (HTTP {resp.status_code}).")
            break

        if "error" in dados:
            # "Google hasn't returned any results" é normal; chave/cota é problema real.
            log(f"  SerpApi: {dados['error']}")
            if resp.status_code in (401, 403, 429):
                raise SerpApiRecusou("SerpApi recusou a chave ou a cota acabou.")
            break

        resultados = dados.get("jobs_results", [])
        log_privado(f"  '{consulta}' página {pagina}: {len(resultados)} vaga(s)")
        vagas.extend(resultados)
        token = (dados.get("serpapi_pagination") or {}).get("next_page_token")
        if not token:
            break
    return vagas


def buscar_gupy(termo: str, filtros: dict) -> list[dict]:
    """Busca na Gupy (portal público, grátis, sem chave). Devolve as vagas no mesmo
    formato usado para as do Google, para o resto do programa tratar tudo igual."""
    # "Brasil" (ou "todos") = sem filtro de estado
    pedidos = [{} if normalizar(e) in ("", "brasil", "todos") else {"state": e}
               for e in filtros["estados_gupy"]] or [{}]
    if filtros["incluir_remoto"]:
        pedidos.append({"workplaceType": "remote"})
    vagas: list[dict] = []
    for extra in pedidos:
        params = {"jobName": termo, "limit": int(filtros["vagas_por_busca_gupy"]), "offset": 0,
                  "sortBy": "publishedDate", "sortOrder": "desc", **extra}  # mais novas primeiro
        dados = None
        for url in GUPY_URLS:
            try:
                resp = requests.get(url, params=params, timeout=30,
                                    headers={"User-Agent": "Mozilla/5.0 (agente-vagas)"})
                if resp.status_code == 200:
                    dados = resp.json()
                    break
            except (requests.RequestException, ValueError):
                continue
        if dados is None:
            log("  Gupy não respondeu a uma busca (tenta de novo na próxima execução).")
            continue
        for g in dados.get("data", []):
            if "talent_pool" in str(g.get("type", "")):   # banco de talentos não é vaga aberta
                continue
            vagas.append(converter_gupy(g))
        time.sleep(PAUSA_ENTRE_BUSCAS_GUPY)
    log_privado(f"  Gupy '{termo}': {len(vagas)} vaga(s)")
    return vagas


def converter_gupy(g: dict) -> dict:
    modelo = {"remote": "remoto", "hybrid": "hibrido", "on-site": "presencial"}.get(
        g.get("workplaceType", ""), "nao_informado")
    cidade, estado = (g.get("city") or "").strip(), (g.get("state") or "").strip()
    uf = SIGLAS_UF.get(normalizar(estado), estado)
    local = f"{cidade} - {uf}" if cidade and uf else (cidade or uf or "")
    tipo = str(g.get("type", ""))
    return {
        "job_id": f"gupy-{g.get('id')}",
        "title": (g.get("name") or "").strip(),
        "company_name": (g.get("careerPageName") or "").strip(),
        "location": local,
        "via": "Gupy",
        "description": g.get("description") or "",
        "extensions": [x for x in [modelo, tipo.replace("vacancy_type_", "")] if x],
        "apply_options": [{"title": "Gupy", "link": g.get("jobUrl") or ""}],
        "_fonte": "gupy", "_modelo": modelo, "_tipo": tipo,
        "_publicada": g.get("publishedDate") or "",
        "_cidade": cidade, "_uf": uf,
    }


def limpar_texto(texto: str) -> str:
    """Tira HTML e junta as linhas; itens de lista sem pontuação ganham ';' no fim."""
    texto = re.sub(r"<\s*(br|/p|/li|/h\d|/div)\s*/?>", "\n", texto or "", flags=re.I)
    texto = re.sub(r"&nbsp;?", " ", texto, flags=re.I)
    texto = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "; ", texto)  # caracteres de controle
    texto = html.unescape(re.sub(r"<[^>]+>", " ", texto))
    texto = re.sub(r"[-�•●▪·]", "; ", texto)  # marcadores do Word
    texto = re.sub(r"([A-ZÀ-Ú&]{2,})([A-ZÀ-Ú][a-zà-ú]{2,})", r"\1 \2", texto)
    texto = re.sub(r"([a-zà-ú])([A-ZÀ-Ú][a-zà-ú]{2,})", r"\1 \2", texto)
    linhas = [re.sub(r"\s+", " ", l).strip() for l in texto.splitlines()]
    linhas = [l for l in linhas if l]
    return " ".join(l if re.search(r"[.;:!?]$", l) else l + ";" for l in linhas)


def nivel_pelo_titulo(titulo: str, tipo: str = "") -> str:
    t = f" {normalizar(titulo)} "
    if "internship" in tipo or re.search(r" (estagi\w*) ", t):
        return "estagio"
    if re.search(r" (coordenador\w*|gerente|supervisor\w*|lider|head|diretor\w*) ", t):
        return "gestao"
    if re.search(r" (especialista) ", t):
        return "especialista"
    if re.search(r" (senior|sr) ", t):
        return "senior"
    if re.search(r" (pleno|pl) ", t):
        return "pleno"
    if "apprentice" in tipo or re.search(r" (junior|jr|aprendiz|trainee) ", t):
        return "junior"
    return "nao_informado"


def resumo_simples(vaga: dict) -> AnaliseVaga:
    """Resumo sem IA, tirado do próprio anúncio (usado quando a cota do Gemini acaba)."""
    texto = limpar_texto(vaga.get("description", ""))
    norm = normalizar(texto)
    # Começa pelas atividades, se o anúncio tiver essa parte; senão, pelo começo
    m = (re.search(r"Responsabilidades e atribui[cç][oõ]es", texto)
         or re.search(r"(Responsabilidades|Atribui[cç][oõ]es|Principais atividades|O que voc[eê] (vai|ir[aá]) fazer)\s*:", texto, re.I))
    corpo = texto[m.end():] if m and m.end() < len(texto) - 80 else texto
    if not m:
        # Sem seção "Responsabilidades": começa na primeira frase que fala do trabalho,
        # pulando a apresentação da empresa ("Somos uma empresa...").
        frases = re.split(r"(?<=[.!?;])\s+", texto)
        trabalho = re.compile(r"\b(voc[eê] (vai|ir[aá]|ser[aá])|atuar[aá]?|respons[aá]vel|realizar|apoiar|executar|"
                              r"auxiliar|buscamos|procuramos|estamos (em busca|procurando|contratando)|"
                              r"principais atividades|desafio)\b", re.I)
        inicio = next((i for i, f in enumerate(frases) if trabalho.search(f)), 0)
        corpo = " ".join(frases[inicio:])
    corpo = re.split(r"Requisitos e qualifica[cç][oõ]es", corpo)[0]
    # tira títulos soltos do começo ("Responsabilidades:", "Principais atividades")
    corpo = re.sub(r"^\W*((responsabilidades|principais atividades|atividades|atribui[cç][oõ]es)\s*:?\s*)+",
                   "", corpo, flags=re.I).strip()
    corpo = re.sub(r"([.;:])(?=[A-ZÀ-Ú])", r"\1 ", corpo)  # espaço que some entre itens
    corpo = corpo.strip(" ;")
    resumo = corpo[:320]
    if len(corpo) > 320:
        corte = max(resumo.rfind(". "), resumo.rfind("; "))
        resumo = (resumo[:corte + 1] if corte > 120 else resumo.rsplit(" ", 1)[0] + "…")
    # Salário só quando o valor vem perto da palavra salário/remuneração/bolsa
    salario = re.search(r"(sal[aá]rio|remunera[cç][aã]o|bolsa)[^.;R]{0,40}"
                        r"(?P<valor>R\$\s?\d[\d.]*(,\d{2})?(\s*(a|-|até|–)\s*R?\$?\s?\d[\d.]*(,\d{2})?)?)", texto, re.I)
    beneficios = list(dict.fromkeys(nome for chave, nome in BENEFICIOS_CONHECIDOS if chave in norm))
    modelo = vaga.get("_modelo", "nao_informado")
    nomes_modelo = {"remoto": "Remoto", "hibrido": "Híbrido", "presencial": "Presencial"}
    lugar = "/".join(x for x in [vaga.get("_cidade", ""), vaga.get("_uf", "")] if x) or "Brasil"
    local_modelo = f"{lugar} – {nomes_modelo[modelo]}" if modelo in nomes_modelo else lugar
    link = next((o["link"] for o in vaga.get("apply_options", []) if link_seguro(o.get("link") or "")), "")
    return AnaliseVaga(
        score=0, cargo=vaga.get("title", ""), empresa=vaga.get("company_name", ""),
        local_modelo=local_modelo, modelo_trabalho=ModeloTrabalho(modelo),
        nivel_vaga=Nivel(nivel_pelo_titulo(vaga.get("title", ""), vaga.get("_tipo", ""))),
        salario=salario.group("valor") if salario else "Não informado",
        beneficios=beneficios or ["Não informados"],
        resumo_descricao=resumo or "Veja os detalhes no site da vaga.",
        motivo_match="", link=link)


def dias_desde_publicacao(vaga: dict) -> float | None:
    """Converte 'há 3 dias' / '5 hours ago' (ou a data exata da Gupy) em dias."""
    if vaga.get("_publicada"):
        try:
            quando = datetime.fromisoformat(vaga["_publicada"].replace("Z", "+00:00"))
            return (datetime.now(timezone.utc) - quando).total_seconds() / 86400
        except ValueError:
            pass
    texto = normalizar((vaga.get("detected_extensions") or {}).get("posted_at", ""))
    m = re.search(r"(\d+)\s*(min|hora|hour|dia|day|semana|week|mes|month)", texto)
    if not m:
        return None
    n, unidade = int(m.group(1)), m.group(2)
    fator = {"min": 1 / 1440, "hora": 1 / 24, "hour": 1 / 24, "dia": 1, "day": 1,
             "semana": 7, "week": 7, "mes": 30, "month": 30}[unidade]
    return n * fator


def motivo_para_descartar(vaga: dict, filtros: dict) -> str | None:
    """Filtros baratos aplicados ANTES da IA (não gastam cota do Gemini)."""
    titulo = normalizar(vaga.get("title", ""))
    for palavra in filtros["palavras_excluidas_no_titulo"]:
        if normalizar(palavra) and normalizar(palavra) in titulo:
            return f"título contém '{palavra}'"
    empresa = normalizar(vaga.get("company_name", ""))
    for excluida in filtros["empresas_excluidas"]:
        if normalizar(excluida) and normalizar(excluida) in empresa:
            return f"empresa excluída '{excluida}'"
    limite = filtros["max_dias_publicacao"]
    dias = dias_desde_publicacao(vaga)
    if limite and dias is not None and dias > limite:
        return f"publicada há {dias:.0f} dias"
    return None


def links_da_vaga(vaga: dict) -> list[dict]:
    """Lista de links de candidatura, os preferidos primeiro."""
    links = [{"titulo": o.get("title", ""), "url": o["link"]}
             for o in vaga.get("apply_options", []) if link_seguro(o.get("link") or "")]
    if not links and link_seguro(vaga.get("share_link") or ""):
        links.append({"titulo": "Google Jobs", "url": vaga["share_link"]})

    def prioridade(item: dict) -> int:
        return next((i for i, d in enumerate(DOMINIOS_PREFERIDOS) if d in item["url"]),
                    len(DOMINIOS_PREFERIDOS))

    return sorted(links, key=prioridade)


# =============================================================================
# 4) CRUZAMENTO VAGA x CURRÍCULO
# =============================================================================

def montar_prompt_vaga(perfil: str, avaliacao: AvaliacaoCurriculo, vaga: dict,
                       links: list[dict]) -> str:
    destaques = "\n".join(f"- {h.get('title', '')}: " + "; ".join(h.get("items", []))
                          for h in vaga.get("job_highlights", []))
    lista_links = "\n".join(f"- {l['titulo']}: {l['url']}" for l in links) or "- (nenhum)"
    return f"""=== CANDIDATO (avaliação do currículo) ===
Nível avaliado: {NOMES_NIVEIS[avaliacao.nivel.value]} ({avaliacao.justificativa_nivel})
Anos de experiência: {avaliacao.anos_experiencia}
Área principal: {avaliacao.area_principal}
Habilidades fortes: {', '.join(avaliacao.habilidades_fortes)}
Estudando agora: {', '.join(avaliacao.em_estudo)}
Lacunas: {', '.join(avaliacao.lacunas)}
Resumo: {avaliacao.resumo_para_triagem}

=== PERFIL E PREFERÊNCIAS ESCRITOS PELO CANDIDATO ===
{perfil}

=== VAGA ===
Título: {vaga.get('title', '')}
Empresa: {vaga.get('company_name', '')}
Local: {vaga.get('location', '')}
Publicada via: {vaga.get('via', '')}
Informações extras: {', '.join(vaga.get('extensions', []))}

Destaques:
{destaques}

Descrição completa:
{(vaga.get('description') or '')[:8000]}

=== LINKS DE CANDIDATURA ===
{lista_links}
"""


def analisar_vaga(cliente: genai.Client, perfil: str, avaliacao: AvaliacaoCurriculo,
                  vaga: dict) -> AnaliseVaga:
    links = links_da_vaga(vaga)
    prompt = montar_prompt_vaga(perfil, avaliacao, vaga, links)
    analise: AnaliseVaga = chamar_gemini(cliente, prompt, INSTRUCOES_VAGA, AnaliseVaga)

    # Garantias pós-IA
    analise.score = max(0, min(100, int(analise.score)))
    analise.salario = analise.salario.strip() or "Não informado"
    analise.beneficios = [b.strip() for b in analise.beneficios if b.strip()] or ["Não informados"]
    urls_validas = [l["url"] for l in links]
    if analise.link not in urls_validas:  # a IA não pode inventar link
        analise.link = urls_validas[0] if urls_validas else ""
    analise.cargo = analise.cargo or vaga.get("title", "")
    analise.empresa = analise.empresa or vaga.get("company_name", "")
    return analise


# =============================================================================
# 5) E-MAIL (Gmail SMTP)
# =============================================================================

def cor_da_nota(score: int) -> str:
    return "#1a7f37" if score >= 90 else "#2f6fde" if score >= 80 else "#b7791f"


def montar_html(aprovadas: list[AnaliseVaga], avaliacao: AvaliacaoCurriculo,
                nota_minima: int) -> str:
    e = html.escape
    cartoes = []
    for v in aprovadas:
        beneficios = "".join(f"<li>{e(b)}</li>" for b in v.beneficios)
        if v.link:
            botao = (f'<a href="{e(v.link, quote=True)}" style="display:inline-block;'
                     f'background:#2f6fde;color:#ffffff;text-decoration:none;padding:10px 18px;'
                     f'border-radius:6px;font-weight:bold;">Candidatar-se</a>')
        else:
            botao = '<em style="color:#777777;">Link não disponível</em>'
        cartoes.append(f"""
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"
       style="border:1px solid #e3e6ea;border-radius:8px;margin:0 0 18px 0;background:#ffffff;">
  <tr><td style="padding:18px 20px;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
      <td style="vertical-align:top;">
        <div style="font-size:18px;font-weight:bold;color:#1f2328;">{e(v.cargo)}</div>
        <div style="font-size:14px;color:#57606a;margin-top:2px;">{e(v.empresa)} · {e(v.local_modelo)}
          · Nível {e(NOMES_NIVEIS[v.nivel_vaga.value])}</div>
      </td>
      <td style="vertical-align:top;text-align:right;width:70px;">
        <span style="display:inline-block;background:{cor_da_nota(v.score)};color:#ffffff;
              font-weight:bold;font-size:16px;padding:6px 10px;border-radius:6px;">{v.score}</span>
      </td>
    </tr></table>
    <p style="margin:14px 0 6px 0;font-size:14px;color:#1f2328;"><strong>Salário:</strong> {e(v.salario)}</p>
    <p style="margin:6px 0 2px 0;font-size:14px;color:#1f2328;"><strong>Benefícios:</strong></p>
    <ul style="margin:0 0 10px 18px;padding:0;font-size:14px;color:#1f2328;">{beneficios}</ul>
    <p style="margin:6px 0;font-size:14px;color:#1f2328;"><strong>Resumo:</strong> {e(v.resumo_descricao)}</p>
    <p style="margin:6px 0 14px 0;font-size:14px;color:#1f2328;background:#f1f8ff;padding:10px;border-radius:6px;">
      <strong>Por que combina:</strong> {e(v.motivo_match)}</p>
    {botao}
  </td></tr>
</table>""")

    data = datetime.now(FUSO_BRASILIA).strftime("%d/%m/%Y %H:%M")
    return f"""<!DOCTYPE html>
<html lang="pt-BR"><body style="margin:0;padding:0;background:#f6f8fa;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f6f8fa;">
<tr><td align="center" style="padding:24px 12px;">
<table role="presentation" width="640" cellpadding="0" cellspacing="0"
       style="max-width:640px;width:100%;font-family:Arial,Helvetica,sans-serif;">
  <tr><td style="padding:0 0 18px 0;">
    <div style="font-size:22px;font-weight:bold;color:#1f2328;">{len(aprovadas)} vaga(s) nova(s) para você</div>
    <div style="font-size:13px;color:#57606a;">Seu nível avaliado: <strong>{e(NOMES_NIVEIS[avaliacao.nivel.value])}</strong>
      · Nota mínima {nota_minima} · {data}</div>
  </td></tr>
  <tr><td>{''.join(cartoes)}</td></tr>
  <tr><td style="font-size:12px;color:#8c959f;padding-top:6px;">
    Enviado automaticamente pelo seu agente de vagas (GitHub Actions).</td></tr>
</table></td></tr></table></body></html>"""


def montar_texto(aprovadas: list[AnaliseVaga]) -> str:
    return "\n".join(
        f"[{v.score}] {v.cargo} – {v.empresa} ({v.local_modelo}) · Nível "
        f"{NOMES_NIVEIS[v.nivel_vaga.value]}\nSalário: {v.salario}\n"
        f"Benefícios: {', '.join(v.beneficios)}\nResumo: {v.resumo_descricao}\n"
        f"Por que combina: {v.motivo_match}\nCandidatar-se: {v.link}\n"
        for v in aprovadas)


def enviar_email(aprovadas: list[AnaliseVaga], avaliacao: AvaliacaoCurriculo, nota_minima: int,
                 usuario: str, senha: str, destino: str) -> None:
    destinatarios = [d.strip() for d in destino.split(",") if d.strip()]
    msg = MIMEMultipart("alternative")
    msg["Subject"] = (f"{len(aprovadas)} vaga(s) nova(s) – melhor: "
                      f"{aprovadas[0].cargo} (nota {aprovadas[0].score})")
    msg["From"] = usuario
    msg["To"] = ", ".join(destinatarios)
    msg.attach(MIMEText(montar_texto(aprovadas), "plain", "utf-8"))
    msg.attach(MIMEText(montar_html(aprovadas, avaliacao, nota_minima), "html", "utf-8"))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as smtp:
        smtp.login(usuario, senha.replace(" ", ""))  # a senha de app vem com espaços
        smtp.sendmail(usuario, destinatarios, msg.as_string())


# =============================================================================
# 6) PÁGINA PÚBLICA (GitHub Pages: docs/index.html lê docs/vagas.json)
# =============================================================================

def texto_limpo(texto: str) -> str:
    """Tira caracteres invisíveis/quebrados que alguns anúncios trazem."""
    texto = re.sub(r"\s*[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ue000-\uf8ff\ufffd]\s*", "; ", texto or "")
    texto = re.sub(r"(;\s*){2,}", "; ", texto)
    return re.sub(r"\s+", " ", texto).strip(" ;")


def atualizar_pagina_publica(analisadas: list[AnaliseVaga]) -> None:
    """Acrescenta TODAS as vagas analisadas ao docs/vagas.json, que a página pública lê
    (a nota mínima vale só para o seu e-mail; a vitrine mostra tudo o que foi encontrado).
    Só dados da VAGA vão para lá: nada de nota, motivo do match ou do seu perfil."""
    historico: list[dict] = []
    if ARQUIVO_HISTORICO.exists():
        try:
            dados = json.loads(ARQUIVO_HISTORICO.read_text(encoding="utf-8"))
            if dados.get("repositorio") in (None, REPOSITORIO):
                historico = dados.get("vagas", [])
        except (json.JSONDecodeError, AttributeError):
            pass

    agora = datetime.now(FUSO_BRASILIA)
    ja_na_pagina = {(normalizar(h.get("cargo", "")), normalizar(h.get("empresa", "")))
                    for h in historico}
    for v in analisadas:
        chave = (normalizar(v.cargo), normalizar(v.empresa))
        if chave in ja_na_pagina:
            continue
        ja_na_pagina.add(chave)
        historico.append({
            "data": agora.isoformat(timespec="minutes"), "cargo": texto_limpo(v.cargo),
            "empresa": texto_limpo(v.empresa), "local_modelo": texto_limpo(v.local_modelo),
            "modelo": v.modelo_trabalho.value, "nivel": NOMES_NIVEIS[v.nivel_vaga.value],
            "salario": texto_limpo(v.salario), "beneficios": [texto_limpo(b) for b in v.beneficios],
            "resumo": texto_limpo(v.resumo_descricao),
            "link": v.link if link_seguro(v.link) else "",
        })

    limite = (agora - timedelta(days=DIAS_NA_PAGINA)).isoformat()
    historico = [h for h in historico if h.get("data", "") >= limite][-MAX_VAGAS_NA_PAGINA:]
    PASTA_PAGINA.mkdir(exist_ok=True)
    ARQUIVO_HISTORICO.write_text(json.dumps(
        {"repositorio": REPOSITORIO, "atualizado_em": agora.isoformat(timespec="minutes"),
         "vagas": historico}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    log(f"Página pública: {len(historico)} vaga(s) nos últimos {DIAS_NA_PAGINA} dias.")


# =============================================================================
# PROGRAMA PRINCIPAL
# =============================================================================

def main() -> int:
    dry_run = os.environ.get("DRY_RUN", "").strip().lower() in ("1", "true", "sim")
    serpapi_key = ler_env("SERPAPI_KEY", obrigatorio=False)   # opcional: a Gupy não precisa
    gemini_key = ler_env("GEMINI_API_KEY")
    # E-mail é opcional: sem GMAIL_USER/GMAIL_APP_PASSWORD as vagas vão só para a página.
    gmail_user = ler_env("GMAIL_USER", obrigatorio=False)
    gmail_senha = ler_env("GMAIL_APP_PASSWORD", obrigatorio=False)
    email_ligado = bool(gmail_user and gmail_senha)
    email_destino = ler_env("EMAIL_DESTINO", obrigatorio=False) or gmail_user

    filtros = carregar_filtros()
    cliente = genai.Client(api_key=gemini_key)
    perfil = carregar_perfil()
    if MODO_DISCRETO:
        log("Modo discreto: detalhes do seu perfil não aparecem neste log público.")

    # 1) Avaliação do currículo
    try:
        avaliacao = avaliar_curriculo(cliente, perfil)
    except genai_errors.ClientError as e:
        if getattr(e, "code", 0) in (400, 401, 403):
            raise SystemExit("ERRO: o Google recusou a GEMINI_API_KEY (chave inválida). Gere uma "
                             "nova em https://aistudio.google.com/apikey e atualize o Secret.")
        raise
    aceitos = niveis_aceitos(filtros, avaliacao)
    log_privado(f"Nível avaliado: {NOMES_NIVEIS[avaliacao.nivel.value]} — "
                f"{avaliacao.justificativa_nivel}")
    log_privado(f"Níveis de vaga aceitos: {', '.join(sorted(aceitos))}")

    # 2) Busca
    termos: list[str] = []
    if filtros["usar_curriculo_na_busca"] or not filtros["termos_busca"]:
        termos += avaliacao.cargos_sugeridos[:3]
    termos += filtros["termos_busca"]
    termos = list(dict.fromkeys(t.strip() for t in termos if t and t.strip()))  # sem repetir
    fontes = [normalizar(f) for f in filtros["fontes"]]
    usar_google = "google" in fontes and bool(serpapi_key)
    if "google" in fontes and not serpapi_key:
        log("Sem SERPAPI_KEY: buscando só na Gupy.")
    consultas = [f"{t} {l}".strip() for t in termos for l in filtros["localizacoes"] or [""]]
    if not usar_google:
        consultas = []
    limite = max(1, int(filtros["limite_buscas_por_execucao"]))
    if len(consultas) > limite:
        # Rodízio: a cada 12 h pega o próximo bloco de buscas, assim todos os cargos
        # são pesquisados ao longo dos dias sem gastar mais da cota da SerpApi.
        turno = int(time.time() // (12 * 3600))
        inicio = (turno * limite) % len(consultas)
        consultas = [consultas[(inicio + k) % len(consultas)] for k in range(limite)]
        log(f"Rodízio: {len(termos)} cargo(s) no total; esta execução pesquisa {limite} combinação(ões).")
    log_privado(f"Buscando: {consultas}")
    if consultas:
        log(f"Google (SerpApi): {len(consultas)} busca(s) nesta execução.")

    vistas = carregar_vistas()
    ja_vistos = set(vistas["job_ids"]) | set(vistas["chaves"])
    novas: list[dict] = []
    nesta_execucao: set[str] = set()

    def resultados_de_todas_as_fontes():
        for consulta in consultas:
            try:
                yield buscar_vagas(serpapi_key, consulta, filtros["paginas_por_busca"])
            except SerpApiRecusou as e:
                log(f"ERRO: {e} Seguindo só com a Gupy.")
                break
        if "gupy" in fontes:
            log(f"Gupy: buscando {len(termos)} cargo(s).")
            for termo in termos:
                yield buscar_gupy(termo, filtros)

    for resultados in resultados_de_todas_as_fontes():
        for vaga in resultados:
            ids = {id_vaga(vaga), chave_vaga(vaga)} - {""}
            if ids & ja_vistos or ids & nesta_execucao:
                continue
            nesta_execucao |= ids
            motivo = motivo_para_descartar(vaga, filtros)
            if motivo:
                log_privado(f"  descartada sem IA: {vaga.get('title')} ({motivo})")
                marcar_vista(vistas, vaga)
                continue
            novas.append(vaga)

    log(f"{len(novas)} vaga(s) nova(s) para analisar.")
    if len(novas) and MODO_DISCRETO:
        log("(títulos e notas ocultos no modo discreto)")
    # As mais novas primeiro (as do Google, sem data exata, vêm antes)
    novas.sort(key=lambda v: dias_desde_publicacao(v) or 0)
    max_ia = int(filtros["max_vagas_analisadas"])
    simples = novas[max_ia:max_ia + int(filtros["max_vagas_resumo_simples"])]
    novas = novas[:max_ia]
    if simples:
        log(f"IA resume {len(novas)}; outras {len(simples)} entram com resumo automático.")

    # 4) Cruzamento com IA + filtros de nível e modelo
    aprovadas: list[tuple[AnaliseVaga, dict]] = []
    analisadas: list[AnaliseVaga] = []   # todas, para a página pública
    for i, vaga in enumerate(novas, 1):
        log_privado(f"[{i}/{len(novas)}] {vaga.get('title')} – {vaga.get('company_name')}")
        try:
            analise = analisar_vaga(cliente, perfil, avaliacao, vaga)
            analisadas.append(analise)
        except CotaGeminiEsgotada as e:
            log(f"  {e} Parando; as restantes serão analisadas na próxima execução.")
            break
        except Exception as e:  # erro numa vaga não derruba as outras
            log(f"  ERRO ao analisar uma vaga (tenta de novo na próxima execução): "
                f"{type(e).__name__}")
            log_privado(f"  detalhe: {e}")
            continue

        nivel, modelo = analise.nivel_vaga.value, analise.modelo_trabalho.value
        log_privado(f"  nota {analise.score} · nível {nivel} · {modelo}")
        if analise.score < filtros["nota_minima"]:
            marcar_vista(vistas, vaga)
        elif nivel not in aceitos:
            log_privado("  fora do filtro de nível")
            marcar_vista(vistas, vaga)
        elif modelo != "nao_informado" and modelo not in filtros["modelos_trabalho_aceitos"]:
            log_privado("  fora do filtro de modelo de trabalho")
            marcar_vista(vistas, vaga)
        else:
            aprovadas.append((analise, vaga))
        if i < len(novas):
            time.sleep(PAUSA_ENTRE_CHAMADAS_IA)

    # Vagas além da cota da IA: resumo automático tirado do próprio anúncio
    for vaga in simples:
        try:
            analisadas.append(resumo_simples(vaga))
            marcar_vista(vistas, vaga)
        except Exception as e:
            log_privado(f"  resumo automático falhou: {type(e).__name__}: {e}")

    # 5) E-mail
    codigo_saida = 0
    aprovadas.sort(key=lambda par: par[0].score, reverse=True)
    lista = [a for a, _ in aprovadas]
    if not lista:
        log(f"Nenhuma vaga nova aprovada (nota >= {filtros['nota_minima']}). Sem e-mail.")
    elif dry_run:
        log("DRY_RUN: e-mail NÃO enviado. Conteúdo:\n" + montar_texto(lista))
    elif not email_ligado:
        log(f"{len(lista)} vaga(s) aprovada(s). E-mail não configurado "
            "(faltam GMAIL_USER/GMAIL_APP_PASSWORD): publicando só na página.")
        for _, vaga in aprovadas:
            marcar_vista(vistas, vaga)
    else:
        try:
            enviar_email(lista, avaliacao, filtros["nota_minima"], gmail_user, gmail_senha,
                         email_destino)
            log(f"E-mail enviado com {len(lista)} vaga(s).")
            for _, vaga in aprovadas:  # só marca como vista depois de enviar
                marcar_vista(vistas, vaga)
        except (smtplib.SMTPException, OSError) as e:
            log(f"ERRO ao enviar e-mail: {e}. Essas vagas serão reenviadas na próxima execução.")
            codigo_saida = 1

    # 6) Memória + página pública
    if dry_run:
        log("DRY_RUN: vagas_vistas.json e a página pública não foram alterados.")
    else:
        salvar_vistas(vistas)
        atualizar_pagina_publica(analisadas)
        log(f"Memória atualizada: {len(vistas['job_ids'])} vaga(s) registrada(s).")
    return codigo_saida


if __name__ == "__main__":
    sys.exit(main())
