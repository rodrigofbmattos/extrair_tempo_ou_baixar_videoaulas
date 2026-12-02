"""
Extrai a estrutura hierárquica de um curso da Plataforma Tutory (módulos → aulas → videoaulas,
com a duração de cada videoaula) para um CSV, ou baixa as videoaulas mantendo essa estrutura
em pastas.

Como a plataforma funciona (mapeado no navegador):
- Página de aulas do curso (…/dash/cursos/<curso>/aulas): cada módulo tem um título <h2>
  (às vezes com uma descrição, ex.: "PRIMEIRA PARTE") e um carrossel de cards de aula
  com links …/playlists/<aula>.
- Página da aula (…/playlists/<aula>): redireciona para o primeiro item e mostra, na lateral,
  a lista de itens (links …/aulas/<item>). O ícone indica o tipo: vídeo ou arquivo (materiais).
- Vídeo: HLS sem DRM em https://media.plataformatutory.com.br/videos/<item>/playlist/master.m3u8
  (variantes 720p/480p/360p). Os segmentos .ts só são entregues com o cabeçalho Origin do player.
- Duração: soma das durações dos segmentos (#EXTINF) da playlist, sem precisar tocar o vídeo.

O Selenium é usado só para o login e para ler a estrutura do curso; durações e downloads são
feitos com requests. Se o ffmpeg estiver instalado, cada vídeo é convertido para .mp4 (sem
recodificar); senão, fica em .ts (abre normalmente no VLC).
"""

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.common.exceptions import TimeoutException

import argparse
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturoSemResposta
from urllib.parse import quote, urljoin, urlparse

import requests
from requests.adapters import HTTPAdapter

from comum_videoaulas import (
    adicionar_argumentos_comuns,
    avisar_credenciais_ausentes,
    carregar_configuracao,
    conferir_resolucoes_do_env,
    escolher_modo,
    format_seconds_to_hhmmss,
    formatar_tamanho,
    limpar_nome,
    remover_se_existir,
    resolucoes_do_env,
    salvar_em_csv,
)

# ======= CONFIGURAÇÕES =======
# Configurações lidas do arquivo .env.tutory, na pasta do script (veja o .env.tutory.exemplo).
# Cada plataforma tem o seu arquivo (.env.estrategia, .env.tutory), para que um script
# nunca leia as configurações do outro.
ARQUIVO_ENV = carregar_configuracao(__file__, ".env.tutory")
USUARIO = os.getenv("USUARIO")
SENHA = os.getenv("SENHA")

# Valores padrão. Podem ser trocados no .env.tutory (URL_AULAS, ARQUIVO_SAIDA, PASTA_DESTINO, RESOLUCOES)
# ou por argumentos de linha de comando, que têm prioridade.
# Veja: python extrair_tempo_ou_baixar_videoaulas_tutory.py --help
URL_AULAS = os.getenv(
    "URL_AULAS",
    "https://fauth.plataformatutory.com.br/dash/cursos/31700d71-fe7c-43d7-8f2c-1e6aa6d2d6a2/aulas",
)
ARQUIVO_SAIDA = os.getenv("ARQUIVO_SAIDA", "Direito Constitucional.csv")
PASTA_DESTINO = os.getenv("PASTA_DESTINO", "downloads")
# Ordem de preferência das resoluções no download (a primeira disponível é usada).
# A plataforma oferece 720p, 480p e 360p.
# (RESOLUCOES vazio no arquivo de configuração vale como não definido.)
RESOLUCOES_TEXTO, RESOLUCOES_PRIORIDADE = resolucoes_do_env("1080p,720p,480p,360p")

# Endereços do player/servidor de vídeos (iguais para todas as escolas da Tutory)
URL_MANIFESTO = "https://media.plataformatutory.com.br/videos/{id}/playlist/master.m3u8"
ORIGEM_PLAYER = "https://player.plataformatutory.com.br"
# Sem estes cabeçalhos o servidor responde aos segmentos com um JSON de erro
# ("Não é possível acessar esta página devido a configurações de privacidade...")
CABECALHOS_MIDIA = {
    "Origin": ORIGEM_PLAYER,
    "Referer": ORIGEM_PLAYER + "/",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/129.0 Safari/537.36",
}

# Quantos segmentos de um vídeo são baixados ao mesmo tempo (pode ser trocado com --conexoes)
CONEXOES_PADRAO = 15
CONEXOES_MAXIMO = 32

# Seletores usados no script (centralizados para facilitar manutenção)
SELECTORES = {
    "email": [
        (By.ID, "email"),
        (By.NAME, "email"),
        (By.CSS_SELECTOR, "input[autocomplete='email']"),
        (By.CSS_SELECTOR, "input[type='email']"),
    ],
    "senha": [
        (By.ID, "password"),
        (By.NAME, "password"),
        (By.CSS_SELECTOR, "input[type='password']"),
    ],
    "botao_entrar": [
        (By.CSS_SELECTOR, "button[type='submit']"),
        (By.XPATH, "//button[contains(., 'Entrar')]"),
    ],
    # Cards de aula na página do curso
    "cards_aulas": "a[href*='/playlists/']",
}

# Lê, na página de aulas do curso, todos os cards de aula com o módulo a que pertencem.
# O módulo é o <h2> do primeiro ancestral do card que contém um <h2>; a descrição do módulo
# (ex.: "PRIMEIRA PARTE", "Art. 139 - 144 CF") são os <p> do cabeçalho desse <h2>.
JS_MODULOS_E_AULAS = """
const saida = [];
const vistos = new Set();
for (const a of document.querySelectorAll(arguments[0])) {
    const url = a.href;
    if (!url || vistos.has(url)) continue;
    vistos.add(url);
    let el = a, h2 = null;
    while (el && !(h2 = el.querySelector('h2'))) el = el.parentElement;
    const cabecalho = h2 && h2.parentElement ? h2.parentElement.parentElement : null;
    const descricao = cabecalho
        ? [...cabecalho.querySelectorAll('p')].map(p => p.textContent.trim()).filter(Boolean).join(' - ')
        : '';
    const h4 = a.querySelector('h4');
    const img = a.querySelector('img');
    const badge = a.querySelector('[data-slot="badge"]');
    saida.push({
        modulo: h2 ? h2.textContent.trim() : '',
        descricao: descricao,
        aula: ((h4 && h4.textContent) || (img && img.alt) || '').trim(),
        quantidade: badge ? badge.textContent.trim() : '',
        url: url,
    });
}
return saida;
"""

# Lê, na página de uma aula, a lista lateral de itens (vídeos e arquivos) daquela aula.
# arguments[0] = id da aula (playlist), para ignorar links de outras aulas.
JS_ITENS_DA_AULA = """
const idAula = arguments[0];
const saida = [];
const vistos = new Set();
for (const a of document.querySelectorAll('a[href*="/aulas/"]')) {
    const href = a.getAttribute('href') || '';
    if (idAula && !href.includes('/playlists/' + idAula + '/aulas/')) continue;
    const span = a.querySelector('span[title]');
    if (!span) continue;  // links "Próximo conteúdo" e similares não têm span[title]
    const id = href.split('/aulas/')[1].split(/[?#/]/)[0];
    if (!id || vistos.has(id)) continue;
    vistos.add(id);
    let tipo = 'outro';
    if (a.querySelector('svg.lucide-video, svg[class*="lucide-video"], svg[class*="lucide-play"]')) tipo = 'video';
    else if (a.querySelector('svg[class*="lucide-file"]')) tipo = 'arquivo';
    saida.push({id: id, titulo: (span.getAttribute('title') || span.textContent).trim(), tipo: tipo});
}
return saida;
"""


class ErroMidia(Exception):
    """Erro ao obter playlist ou segmento de vídeo."""


# ======= CONFIGURAÇÃO DO NAVEGADOR =======
def iniciar_driver(headless=False):
    """
    Inicializa o driver do Chrome com opções básicas.
    Em headless, uma verificação extra no login (se aparecer) não poderá ser resolvida.
    """
    options = webdriver.ChromeOptions()
    if headless:
        options.add_argument("--headless=new")
        options.add_argument("--window-size=1920,1080")
    options.add_argument("--start-maximized")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--mute-audio")
    return webdriver.Chrome(options=options)


# ======= FUNÇÕES AUXILIARES =======
def base_do_site(url):
    """
    Retorna "https://dominio" a partir de uma URL (cada escola da Tutory tem seu subdomínio).
    """
    partes = urlparse(url)
    return f"{partes.scheme}://{partes.netloc}"


def id_da_playlist(url):
    """
    Extrai o id da aula (playlist) de uma URL …/playlists/<id>[/aulas/<item>].
    """
    m = re.search(r"/playlists/([^/?#]+)", url or "")
    return m.group(1) if m else ""


def primeiro_visivel(driver, locator_list, timeout=15):
    """
    Retorna o primeiro elemento visível e habilitado entre vários seletores (a página de login
    tem dois formulários, um para cada layout, e só um deles fica visível).
    """
    def procurar(d):
        for by, sel in locator_list:
            for el in d.find_elements(by, sel):
                try:
                    if el.is_displayed() and el.is_enabled():
                        return el
                except Exception:
                    continue
        return False

    try:
        return WebDriverWait(driver, timeout).until(procurar)
    except TimeoutException:
        return None


def sem_numeracao(titulo):
    """
    Remove a numeração do início do título ("01 - ", "02. ", "08- ") para não repetir
    o número que o script já coloca no nome do arquivo.
    """
    novo = re.sub(r"^\s*(aula\s*)?\d{1,3}\s*[-.–‐)]+\s*", "", titulo or "", flags=re.IGNORECASE)
    return novo or titulo


def nome_do_modulo(aula):
    """
    Nome completo do módulo: título + descrição (ex.: "CONTROLE ... - TEORIA - PRIMEIRA PARTE").
    """
    if aula["descricao"]:
        return f"{aula['modulo']} - {aula['descricao']}"
    return aula["modulo"] or "(sem módulo)"


# ======= LOGIN E ESTRUTURA DO CURSO (SELENIUM) =======
def aguardar_enter(evento):
    """
    Espera o usuário apertar Enter no terminal (roda em uma thread separada).
    """
    try:
        input()
    except EOFError:
        pass
    evento.set()


def logado(driver):
    """
    Considera o login feito quando o navegador está em uma página /dash.
    """
    try:
        url = driver.current_url
    except Exception:
        return False
    return "/dash" in url and "/login" not in url


def realizar_login(driver, usuario, senha, url_aulas):
    """
    Faz o login preenchendo e-mail e senha. Se o login não se completar sozinho (senha incorreta,
    verificação extra etc.), espera o usuário concluir manualmente no navegador ou apertar Enter.
    """
    print("🔐 Iniciando processo de login...")
    url_login = f"{base_do_site(url_aulas)}/login?callbackUrl={quote(url_aulas, safe='')}"
    driver.get(url_login)
    time.sleep(1)

    if logado(driver):
        print("✅ Sessão já estava ativa.")
        return True

    email_input = primeiro_visivel(driver, SELECTORES["email"], timeout=20)
    senha_input = primeiro_visivel(driver, SELECTORES["senha"], timeout=10)
    if email_input and senha_input:
        email_input.clear()
        email_input.send_keys(usuario)
        print("✅ Email preenchido.")
        senha_input.clear()
        senha_input.send_keys(senha)
        print("🔑 Senha preenchida.")

        botao = primeiro_visivel(driver, SELECTORES["botao_entrar"], timeout=5)
        if botao:
            try:
                botao.click()
            except Exception:
                driver.execute_script("arguments[0].click();", botao)
            print("▶️ Botão 'Entrar' clicado automaticamente.")
        else:
            print("⚠️ Botão 'Entrar' não encontrado. Clique manualmente no navegador.")
    else:
        print("⚠️ Não encontrei os campos de login. Faça o login manualmente no navegador.")

    try:
        WebDriverWait(driver, 20).until(logado)
        print("✅ Login realizado.")
        return True
    except TimeoutException:
        pass

    # Login não concluiu sozinho: espera ação manual
    print("⚠️ O login não foi concluído automaticamente.\n"
          "   Conclua o login na janela do Chrome (confira a senha ou resolva a verificação)\n"
          "   e aperte Enter aqui para continuar...")
    evento = threading.Event()
    threading.Thread(target=aguardar_enter, args=(evento,), daemon=True).start()
    ultimo_aviso = time.time()
    while not evento.is_set():
        if logado(driver):
            print("✅ Login realizado.")
            return True
        if time.time() - ultimo_aviso > 15:
            print("⏳ Aguardando o login...")
            ultimo_aviso = time.time()
        time.sleep(1)
    return logado(driver) or "/login" not in driver.current_url


def esperar_lista_estavel(driver, script, *args, timeout=30, estabilidade=1.5):
    """
    Executa o script JS repetidamente até ele retornar uma lista não vazia que não mude
    de tamanho por `estabilidade` segundos (a página é renderizada aos poucos).
    Retorna a lista (vazia se nada aparecer dentro do timeout).
    """
    fim = time.time() + timeout
    ultimo, desde = None, None
    resultado = []
    while time.time() < fim:
        try:
            resultado = driver.execute_script(script, *args) or []
        except Exception:
            resultado = []
        if resultado:
            if ultimo is not None and len(resultado) == ultimo:
                if time.time() - desde >= estabilidade:
                    return resultado
            else:
                ultimo, desde = len(resultado), time.time()
        time.sleep(0.5)
    return resultado


def obter_aulas_do_curso(driver, url_aulas):
    """
    Abre a página de aulas do curso e retorna a lista de aulas (dicionários com
    modulo, descricao, aula, quantidade e url), na ordem da página.
    """
    print("🔎 Indo para a página de aulas do curso...")
    driver.get(url_aulas)
    # Rola até o fim para garantir que todos os módulos foram renderizados
    for _ in range(3):
        driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
        time.sleep(0.7)
    driver.execute_script("window.scrollTo(0, 0);")

    aulas = esperar_lista_estavel(driver, JS_MODULOS_E_AULAS, SELECTORES["cards_aulas"], timeout=40)
    modulos = []
    for a in aulas:
        nome = nome_do_modulo(a)
        if nome not in modulos:
            modulos.append(nome)
    print(f"📚 {len(modulos)} módulos e {len(aulas)} aulas encontrados.")
    return aulas


def obter_itens_da_aula(driver, url_aula, quantidade_esperada=None, tentativas=2):
    """
    Abre a página de uma aula e retorna a lista de itens (id, titulo, tipo) da lista lateral.
    Se a lista vier vazia ou com quantidade diferente da do card ("12 Aulas"), recarrega a página.
    """
    esperado = None
    m = re.search(r"\d+", quantidade_esperada or "")
    if m:
        esperado = int(m.group())

    itens = []
    for tentativa in range(1, tentativas + 1):
        driver.get(url_aula)
        itens = esperar_lista_estavel(driver, JS_ITENS_DA_AULA, id_da_playlist(url_aula), timeout=30,
                                      estabilidade=1.5 * tentativa)
        if itens and (esperado is None or len(itens) == esperado):
            return itens
        if tentativa < tentativas:
            print(f"   ↻ Lista com {len(itens)} itens (esperado: {esperado}). Recarregando a aula...")
    if itens and esperado is not None and len(itens) != esperado:
        print(f"   ⚠️ A aula indica {esperado} itens, mas a lista mostrou {len(itens)}. Seguindo com o que foi lido.")
    return itens


def numerar_aulas(aulas):
    """
    Acrescenta a cada aula o número do módulo (na ordem da página) e o número da aula dentro
    do módulo. Usado para numerar as pastas no download.
    """
    modulos = {}
    for aula in aulas:
        nome = nome_do_modulo(aula)
        if nome not in modulos:
            modulos[nome] = {"numero": len(modulos) + 1, "aulas": 0}
        modulos[nome]["aulas"] += 1
        aula["nome_modulo"] = nome
        aula["num_modulo"] = modulos[nome]["numero"]
        aula["num_aula"] = modulos[nome]["aulas"]
    return aulas


def eh_material(titulo):
    """
    Itens de materiais (PDFs) às vezes aparecem com ícone de vídeo; o título os denuncia.
    """
    return re.search(r"\bMATERIA(L|IS)\b", titulo or "", re.IGNORECASE) is not None


def videoaulas_da_aula(sessao, itens, resolucoes_prioridade):
    """
    Consulta a playlist HLS de cada item e devolve só as videoaulas, na ordem da aula,
    como lista de (item, video), onde video = (resolucao, segmentos, duracao, banda, banda_e_media) ou None quando
    o item deveria ser vídeo mas não tem vídeo disponível (ex.: "Vídeo em processamento").
    Materiais (arquivos) são descartados.
    """
    videoaulas = []
    for item in itens:
        if item["tipo"] == "arquivo":
            print(f"   📄 Ignorando material: {item['titulo']}")
            continue
        try:
            video = obter_video(sessao, item["id"], resolucoes_prioridade)
        except ErroMidia as e:
            print(f"   ⚠️ {item['titulo']}: {e}")
            video = None
        if video is None and eh_material(item["titulo"]):
            print(f"   📄 Ignorando material: {item['titulo']}")
            continue
        videoaulas.append((item, video))
    return videoaulas


def percorrer_videoaulas(driver, url_aulas, sessao, callback, resolucoes_prioridade=RESOLUCOES_PRIORIDADE,
                         limite_aulas=None, limite_videos=None):
    """
    Percorre as aulas do curso e chama callback(aula, idx, item, total_videos, video) para cada
    videoaula. video = (resolucao, segmentos, duracao, banda, banda_e_media) — veja obter_video — ou None se o
    vídeo estiver indisponível.
    Itens que não são vídeo (ex.: "00 - MATERIAIS") são ignorados.
    limite_aulas / limite_videos restringem a quantidade processada (útil para testes).
    """
    aulas = numerar_aulas(obter_aulas_do_curso(driver, url_aulas))
    if not aulas:
        print("❌ Nenhuma aula encontrada. Confira a URL_AULAS e se o login foi feito.")
        return
    if limite_aulas is not None and len(aulas) > limite_aulas:
        print(f"ℹ️ Limite ativo: processando {limite_aulas} de {len(aulas)} aulas.")
        aulas = aulas[:limite_aulas]

    modulo_atual = None
    for aula in aulas:
        if aula["nome_modulo"] != modulo_atual:
            modulo_atual = aula["nome_modulo"]
            print(f"\n📦 Módulo {aula['num_modulo']:02d}: {modulo_atual}")
        print(f"📖 Aula: {aula['aula']} ({aula['quantidade']})")

        itens = obter_itens_da_aula(driver, aula["url"], aula["quantidade"])
        if not itens:
            print("⚠️ Não consegui ler a lista de itens desta aula. Pulando.")
            continue

        if limite_videos is not None:
            # consulta só o necessário (materiais + os N primeiros vídeos)
            itens = itens[:limite_videos + sum(1 for i in itens if i["tipo"] == "arquivo" or eh_material(i["titulo"]))]
        videos = videoaulas_da_aula(sessao, itens, resolucoes_prioridade)

        total_videos = len(videos)
        if limite_videos is not None and total_videos > limite_videos:
            print(f"ℹ️ Limite ativo: processando {limite_videos} vídeos desta aula.")
            videos = videos[:limite_videos]

        for idx, (item, video) in enumerate(videos, start=1):
            callback(aula, idx, item, total_videos, video)


# ======= HLS (REQUESTS) =======
def criar_sessao_midia():
    """
    Cria uma requests.Session com os cabeçalhos exigidos pelo servidor de vídeos.
    """
    sessao = requests.Session()
    sessao.headers.update(CABECALHOS_MIDIA)
    # Mais conexões simultâneas por servidor (o padrão do requests é 10), para o download em paralelo
    adaptador = HTTPAdapter(pool_connections=4, pool_maxsize=CONEXOES_MAXIMO)
    sessao.mount("https://", adaptador)
    sessao.mount("http://", adaptador)
    return sessao


def baixar_texto(sessao, url, tentativas=3):
    """
    Baixa um arquivo de texto (playlist .m3u8). Retorna None se o servidor responder 403/404
    (o item não tem vídeo); levanta ErroMidia em outras falhas.
    """
    ultimo_erro = None
    for tentativa in range(1, tentativas + 1):
        try:
            resposta = sessao.get(url, timeout=30)
            if resposta.status_code in (403, 404):
                return None
            resposta.raise_for_status()
            return resposta.text
        except requests.RequestException as e:
            ultimo_erro = e
            time.sleep(tentativa * 2)
    raise ErroMidia(f"falha ao baixar {url}: {ultimo_erro}")


def ler_variantes(texto_master, url_master):
    """
    Lê as variantes (resoluções) de uma master playlist.
    Retorna lista de dicionários {resolucao, banda, banda_media, url}, ordenada da maior para a
    menor resolução. banda = taxa MÁXIMA (BANDWIDTH); banda_media = taxa média (AVERAGE-BANDWIDTH),
    0 se a playlist não informar.
    """
    variantes = []
    linhas = [l.strip() for l in texto_master.splitlines()]
    for i, linha in enumerate(linhas):
        if not linha.startswith("#EXT-X-STREAM-INF"):
            continue
        uri = next((l for l in linhas[i + 1:] if l and not l.startswith("#")), None)
        if not uri:
            continue
        m_res = re.search(r"RESOLUTION=\d+x(\d+)", linha)
        # (?<![-\w]) evita ler o AVERAGE-BANDWIDTH no lugar do BANDWIDTH
        m_banda = re.search(r"(?<![-\w])BANDWIDTH=(\d+)", linha)
        m_media = re.search(r"AVERAGE-BANDWIDTH=(\d+)", linha)
        variantes.append({
            "resolucao": f"{m_res.group(1)}p" if m_res else None,
            "banda": int(m_banda.group(1)) if m_banda else 0,
            "banda_media": int(m_media.group(1)) if m_media else 0,
            "url": urljoin(url_master, uri),
        })
    variantes.sort(key=lambda v: (int((v["resolucao"] or "0p")[:-1]), v["banda"]), reverse=True)
    return variantes


def escolher_variante(variantes, resolucoes_prioridade):
    """
    Escolhe a variante pela ordem de preferência; se nenhuma existir, usa a de maior resolução.
    """
    for resolucao in resolucoes_prioridade:
        for v in variantes:
            if v["resolucao"] == resolucao:
                return v
    if variantes:
        print(f"⚠️ Nenhuma das resoluções preferidas disponível. Usando {variantes[0]['resolucao']}.")
        return variantes[0]
    return None


def ler_segmentos(texto_playlist, url_playlist):
    """
    Lê uma media playlist e retorna lista de (duracao, url_segmento).
    Levanta ErroMidia se o conteúdo for criptografado (não suportado).
    """
    for linha in texto_playlist.splitlines():
        if linha.startswith("#EXT-X-KEY") and "METHOD=NONE" not in linha:
            raise ErroMidia("vídeo criptografado (EXT-X-KEY) — não suportado por este script")
    segmentos = []
    duracao = None
    for linha in texto_playlist.splitlines():
        linha = linha.strip()
        if linha.startswith("#EXTINF:"):
            try:
                duracao = float(linha[len("#EXTINF:"):].split(",")[0])
            except ValueError:
                duracao = 0.0
        elif linha and not linha.startswith("#"):
            segmentos.append((duracao or 0.0, urljoin(url_playlist, linha)))
            duracao = None
    return segmentos


def obter_video(sessao, id_item, resolucoes_prioridade=RESOLUCOES_PRIORIDADE):
    """
    Busca a playlist do vídeo e retorna (resolucao, segmentos, duracao_total_em_segundos, banda,
    banda_e_media), ou None se o item não tiver vídeo. banda = taxa (bits/s) anunciada na master
    playlist — a média, se informada (banda_e_media=True), senão a máxima —, usada para estimar o
    tamanho do arquivo só quando o servidor não informa o tamanho dos segmentos (veja calcular_tamanho_total).
    """
    url_master = URL_MANIFESTO.format(id=id_item)
    texto = baixar_texto(sessao, url_master)
    if texto is None:
        return None

    if "#EXT-X-STREAM-INF" in texto:
        variante = escolher_variante(ler_variantes(texto, url_master), resolucoes_prioridade)
        if variante is None:
            raise ErroMidia("master playlist sem variantes")
        url_playlist = variante["url"]
        resolucao = variante["resolucao"]
        banda_e_media = bool(variante["banda_media"])
        banda = variante["banda_media"] or variante["banda"]
        texto = baixar_texto(sessao, url_playlist)
        if texto is None:
            raise ErroMidia(f"playlist da resolução {resolucao} indisponível")
    else:  # já é uma media playlist
        url_playlist, resolucao, banda, banda_e_media = url_master, None, 0, False

    segmentos = ler_segmentos(texto, url_playlist)
    if not segmentos:
        raise ErroMidia("playlist sem segmentos")
    return resolucao, segmentos, sum(d for d, _ in segmentos), banda, banda_e_media


# ======= DOWNLOAD =======
def tamanho_do_segmento(sessao, url):
    """
    Tamanho (bytes) de um segmento informado pelo servidor via HEAD, sem baixá-lo; None se não
    for possível saber (sem content-length, erro ou resposta JSON de bloqueio).
    """
    for tentativa in range(1, 3):
        try:
            resposta = sessao.head(url, timeout=20, allow_redirects=True)
            if resposta.status_code != 200 or "json" in resposta.headers.get("content-type", ""):
                return None
            return int(resposta.headers.get("content-length", 0)) or None
        except (requests.RequestException, ValueError):
            time.sleep(tentativa)
    return None


def calcular_tamanho_total(sessao, segmentos, banda=0, banda_e_media=False, paralelismo=16):
    """
    Calcula o tamanho total do vídeo antes do download.
    - Exato: soma do tamanho de cada segmento (requisições HEAD em paralelo, sem baixar o vídeo).
    - Estimado: se só parte dos segmentos informar o tamanho, extrapola pela média de bytes por
      segundo desses segmentos; se nenhum informar, usa a taxa da playlist x duração (exata com a
      taxa média; acima do real com a taxa máxima).
    Retorna (tamanho_em_bytes ou None, exato: bool, texto explicando a origem).
    """
    duracao_total = sum(d for d, _ in segmentos)
    urls = [url for _, url in segmentos]
    with ThreadPoolExecutor(max_workers=paralelismo) as executor:
        tamanhos = list(executor.map(lambda u: tamanho_do_segmento(sessao, u), urls))
    if tamanhos and all(t is not None for t in tamanhos):
        return sum(tamanhos), True, "exato"

    conhecidos = [(d, t) for (d, _), t in zip(segmentos, tamanhos) if t is not None]
    duracao_conhecida = sum(d for d, _ in conhecidos)
    if conhecidos and duracao_conhecida > 0:
        bytes_por_segundo = sum(t for _, t in conhecidos) / duracao_conhecida
        duracao_restante = sum(d for (d, _), t in zip(segmentos, tamanhos) if t is None)
        return (int(sum(t for _, t in conhecidos) + bytes_por_segundo * duracao_restante), False,
                f"estimado: {len(conhecidos)} de {len(segmentos)} segmentos informaram o tamanho")
    if banda and duracao_total:
        if banda_e_media:
            return int(banda / 8 * duracao_total), False, "estimado pela taxa média da playlist"
        return (int(banda / 8 * duracao_total), False,
                "estimado pela taxa máxima da playlist; o real deve ser menor")
    return None, False, ""


def baixar_segmento(sessao, url, tentativas=4, parar=None):
    """
    Baixa um segmento .ts e confere se o conteúdo é mesmo vídeo (o servidor responde com
    status 200 e um JSON de erro quando bloqueia a requisição).
    parar (threading.Event): quando ligado, desiste das próximas tentativas — usado para encerrar
    rápido os downloads em paralelo depois de um erro ou de um Ctrl+C.
    """
    ultimo_erro = None
    for tentativa in range(1, tentativas + 1):
        if parar is not None and parar.is_set():
            raise ErroMidia("download cancelado")
        try:
            resposta = sessao.get(url, timeout=60)
            resposta.raise_for_status()
            dados = resposta.content
            # Bloqueio: o servidor responde 200 com um JSON de erro no lugar do vídeo. Só é tratado
            # como bloqueio se o servidor disser que é JSON ou se o conteúdo for mesmo um JSON
            # válido (um pedaço de vídeo pode, por acaso, começar com "{").
            e_json = "json" in resposta.headers.get("content-type", "")
            if e_json or dados[:1] == b"{":
                mensagem = None
                try:
                    corpo = resposta.json()
                    mensagem = (corpo.get("error") or corpo.get("message") or str(corpo)
                                if isinstance(corpo, dict) else str(corpo))
                except ValueError:
                    if e_json:
                        mensagem = dados[:200].decode("utf-8", "replace")
                if mensagem is not None:
                    raise ErroMidia(f"servidor recusou o segmento: {mensagem}")
            if not dados:
                raise ErroMidia("segmento vazio")
            return dados
        except (requests.RequestException, ErroMidia) as e:
            ultimo_erro = e
            if tentativa == tentativas:
                break  # última tentativa: não há por que esperar
            if parar is not None:
                parar.wait(tentativa * 2)  # espera, mas acorda na hora se o download for cancelado
            else:
                time.sleep(tentativa * 2)
    raise ErroMidia(f"falha ao baixar segmento {url.rsplit('/', 1)[-1]}: {ultimo_erro}")


def ffmpeg_disponivel():
    return shutil.which("ffmpeg") is not None


def converter_para_mp4(caminho_ts, caminho_mp4):
    """
    Converte .ts para .mp4 sem recodificar (rápido e sem perda). Retorna True se deu certo.
    """
    temporario = caminho_mp4 + ".part.mp4"
    comando = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", caminho_ts,
        # Copia só vídeo e áudio: vídeos HLS às vezes têm uma trilha de metadados (ID3) que o
        # .mp4 não aceita e faria a conversão falhar.
        "-map", "0:v?", "-map", "0:a?", "-c", "copy", "-bsf:a", "aac_adtstoasc",
        "-movflags", "+faststart",
        temporario,
    ]
    try:
        subprocess.run(comando, check=True)
        os.replace(temporario, caminho_mp4)
        return True
    except (subprocess.CalledProcessError, OSError) as e:
        print(f"\n⚠️ ffmpeg falhou ({e}); o vídeo fica em .ts.")
        remover_se_existir(temporario)
        return False
    except KeyboardInterrupt:
        remover_se_existir(temporario)  # Ctrl+C no meio da conversão
        raise


def esperar_resultado(futuro):
    """
    Espera o resultado de uma tarefa em paralelo em intervalos curtos — assim o Ctrl+C é atendido
    na hora também no Windows (uma espera sem intervalo só seria interrompida no fim da tarefa).
    """
    while True:
        try:
            return futuro.result(timeout=0.5)
        except FuturoSemResposta:
            continue


def baixar_video_hls(sessao, segmentos, caminho_base, converter_mp4=True, banda=0, conexoes=CONEXOES_PADRAO,
                     banda_e_media=False):
    """
    Baixa todos os segmentos em "<caminho_base>.part.ts" e, ao final, converte para
    "<caminho_base>.mp4" (com ffmpeg) ou renomeia para "<caminho_base>.ts".
    Os segmentos são baixados em paralelo (`conexoes` ao mesmo tempo) e gravados na ordem certa;
    no máximo 2 x conexoes segmentos ficam na memória.
    Antes de baixar, consulta o tamanho de todos os segmentos e mostra o tamanho exato do vídeo
    (veja calcular_tamanho_total); com ele, a porcentagem é calculada em bytes. Se o servidor não
    informar os tamanhos, mostra uma estimativa, refinada com o que já foi baixado, e a
    porcentagem é calculada pelos segmentos. Ao final, mostra o tamanho do arquivo salvo.
    Um download interrompido nunca é confundido com um arquivo completo.
    Retorna o caminho final, ou None em caso de erro.
    """
    caminho_temporario = caminho_base + ".part.ts"
    total = len(segmentos)
    total_bytes = 0
    duracao_total = sum(d for d, _ in segmentos)

    tamanho_total, exato, origem = calcular_tamanho_total(sessao, segmentos, banda, banda_e_media)
    if tamanho_total and exato:
        texto_total = formatar_tamanho(tamanho_total)
        print(f"📦 Tamanho do vídeo: {texto_total}")
    elif tamanho_total:
        texto_total = f"~{formatar_tamanho(tamanho_total)}"
        print(f"📦 Tamanho do vídeo: {texto_total} ({origem})")
    else:
        texto_total = "tamanho desconhecido"
        print("📦 Tamanho do vídeo: desconhecido")

    duracao_baixada = 0.0
    inicio = time.time()
    parar = threading.Event()
    executor = ThreadPoolExecutor(max_workers=conexoes)
    janela = conexoes * 2   # segmentos pedidos à frente do que já foi gravado
    pendentes = {}          # índice do segmento -> tarefa
    proximo = 0             # próximo segmento a ser pedido
    try:
        with open(caminho_temporario, "wb") as arquivo:
            for n in range(total):
                # Mantém sempre `janela` segmentos sendo baixados à frente
                while proximo < total and proximo < n + janela:
                    pendentes[proximo] = executor.submit(baixar_segmento, sessao, segmentos[proximo][1], parar=parar)
                    proximo += 1

                # Grava na ordem: espera o segmento n (os seguintes continuam chegando em paralelo)
                dados = esperar_resultado(pendentes.pop(n))
                arquivo.write(dados)
                total_bytes += len(dados)
                duracao_baixada += segmentos[n][0]

                # Sem tamanho exato, a estimativa é refinada com o que já foi baixado
                if not exato and duracao_baixada > 0 and duracao_total > 0:
                    estimativa = total_bytes / duracao_baixada * duracao_total
                    texto_total = (formatar_tamanho(total_bytes) if n + 1 == total
                                   else f"~{formatar_tamanho(estimativa)}")

                decorrido = time.time() - inicio
                velocidade = (total_bytes / 1024 / 1024) / decorrido if decorrido > 0 else 0
                if exato:
                    porcentagem = min(total_bytes * 100 / tamanho_total, 100.0)
                else:
                    porcentagem = (n + 1) * 100 / total
                sys.stdout.write(
                    f"\r⬇️ Download: {porcentagem:.1f}% "
                    f"(segmento {n + 1}/{total}, {formatar_tamanho(total_bytes)} de {texto_total}) "
                    f"[{int(decorrido // 60):02d}:{int(decorrido % 60):02d}, {velocidade:.2f}MB/s]   "
                )
                sys.stdout.flush()
        print()

        if converter_mp4 and ffmpeg_disponivel():
            caminho_final = caminho_base + ".mp4"
            if converter_para_mp4(caminho_temporario, caminho_final):
                os.remove(caminho_temporario)
                # O .mp4 fica um pouco menor que o .ts baixado (o formato .ts tem mais "embalagem")
                print(f"✅ Download concluído: {os.path.basename(caminho_final)} "
                      f"({formatar_tamanho(os.path.getsize(caminho_final))}; "
                      f"baixado em .ts: {formatar_tamanho(total_bytes)})")
                return caminho_final

        caminho_final = caminho_base + ".ts"
        os.replace(caminho_temporario, caminho_final)
        print(f"✅ Download concluído: {os.path.basename(caminho_final)} "
              f"({formatar_tamanho(os.path.getsize(caminho_final))})")
        return caminho_final

    except (ErroMidia, OSError) as e:
        print(f"\n❌ Erro ao baixar: {e}")
        remover_se_existir(caminho_temporario)
        return None
    except KeyboardInterrupt:
        # Ctrl+C: apaga o arquivo parcial e deixa a interrupção seguir (o script encerra
        # normalmente, fechando o navegador). Na próxima execução, o vídeo é baixado de novo.
        remover_se_existir(caminho_temporario)
        print("\n⏹️ Download interrompido; o arquivo parcial foi apagado.")
        raise
    finally:
        # Cancela o que ainda não começou e faz as tarefas em andamento desistirem logo
        parar.set()
        executor.shutdown(wait=False, cancel_futures=True)


def construir_caminho_base(pasta, aula, idx, titulo_video, resolucao, limite_caminho=250):
    """
    Monta o caminho (sem extensão) do vídeo seguindo a hierarquia do curso:
        <pasta>/<NN - Módulo>/<NN - Aula>/<NN - Videoaula> (<resolução>)
    Encurta o nome do arquivo para o caminho completo não passar do limite do Windows (260).
    Cria as pastas, se necessário.
    """
    pasta_modulo = f"{aula['num_modulo']:02d} - {limpar_nome(aula['nome_modulo'], 70)}"
    pasta_aula = f"{aula['num_aula']:02d} - {limpar_nome(aula['aula'], 70)}"
    diretorio = os.path.join(pasta, pasta_modulo, pasta_aula)
    os.makedirs(diretorio, exist_ok=True)

    sufixo = f" ({resolucao})" if resolucao else ""
    nome = f"{idx:02d} - {limpar_nome(sem_numeracao(titulo_video), 0)}"
    espaco = limite_caminho - len(os.path.abspath(diretorio)) - 1 - len(sufixo) - len(".part.mp4")
    if len(nome) > espaco:
        nome = nome[:max(espaco, 20)]
    nome = nome.rstrip(". ")
    return os.path.join(diretorio, nome + sufixo)


def limpar_sobras_de_downloads(pasta, idade_minima=300):
    """
    Apaga os arquivos temporários (.part.ts e .part.mp4) deixados em `pasta` (e subpastas) por
    execuções encerradas sem chance de limpeza (janela do terminal fechada, queda de energia etc.).
    Por segurança, mantém os modificados nos últimos `idade_minima` segundos, caso haja outro
    download em andamento na mesma pasta.
    """
    agora = time.time()
    removidos = 0
    for raiz, _, nomes in os.walk(pasta):
        for nome in nomes:
            if not nome.lower().endswith((".part.ts", ".part.mp4")):
                continue
            caminho = os.path.join(raiz, nome)
            try:
                if agora - os.path.getmtime(caminho) >= idade_minima:
                    os.remove(caminho)
                    removidos += 1
            except OSError:
                pass
    if removidos:
        print(f"🧹 {removidos} arquivo(s) temporário(s) de downloads interrompidos apagado(s).")


def ja_baixado(caminho_base):
    """
    Retorna o caminho do arquivo já baixado (.mp4 ou .ts), ou None.
    """
    for ext in (".mp4", ".ts"):
        if os.path.exists(caminho_base + ext) and os.path.getsize(caminho_base + ext) > 0:
            return caminho_base + ext
    return None


# ======= MODOS =======
def coletar_aulas_e_videoaulas(driver, url_aulas, limite_aulas=None, limite_videos=None,
                               resolucoes_prioridade=RESOLUCOES_PRIORIDADE):
    """
    Coleta módulos, aulas e videoaulas com a duração de cada vídeo (lida da playlist da
    resolução escolhida por resolucoes_prioridade).
    Retorna lista de tuplas: (modulo, aula, numero_video, titulo_video, duracao).
    """
    resultado = []
    sessao = criar_sessao_midia()
    soma = {"segundos": 0.0}

    def callback(aula, idx, item, total_videos, video):
        if video is None:
            duracao = "VÍDEO INDISPONÍVEL"
        else:
            duracao = format_seconds_to_hhmmss(video[2]) or "DURAÇÃO N/D"
            soma["segundos"] += video[2]
        print(f"   🕒 Vídeo {idx}/{total_videos}: {item['titulo']} - {duracao}")
        resultado.append((aula["nome_modulo"], aula["aula"], idx, item["titulo"], duracao))

    percorrer_videoaulas(driver, url_aulas, sessao, callback, resolucoes_prioridade, limite_aulas, limite_videos)
    print(f"\n⏱️ Duração total: {format_seconds_to_hhmmss(soma['segundos'])}")
    return resultado


def realizar_downloads(driver, url_aulas, pasta_destino=PASTA_DESTINO, resolucoes_prioridade=RESOLUCOES_PRIORIDADE,
                       limite_aulas=None, limite_videos=None, converter_mp4=True, conexoes=CONEXOES_PADRAO):
    """
    Percorre as aulas e baixa os vídeos em pasta_destino, em pastas por módulo e aula,
    escolhendo a resolução pela ordem de resolucoes_prioridade e baixando `conexoes`
    segmentos de cada vídeo ao mesmo tempo.
    Retorna a lista de vídeos processados.
    """
    print("📥 Iniciando processo de download das videoaulas...")
    if converter_mp4 and not ffmpeg_disponivel():
        print("ℹ️ ffmpeg não encontrado: os vídeos serão salvos em .ts (abrem no VLC). "
              "Instale o ffmpeg para salvar em .mp4.")
    os.makedirs(pasta_destino, exist_ok=True)
    limpar_sobras_de_downloads(pasta_destino)
    sessao = criar_sessao_midia()
    resultados = []

    def callback(aula, idx, item, total_videos, video):
        resultados.append((aula["nome_modulo"], aula["aula"], idx, item["titulo"]))
        print(f"▶️ {idx}/{total_videos} - {item['titulo']}")
        if video is None:
            print("❌ Vídeo indisponível na plataforma (ex.: 'Vídeo em processamento'). Pulando.")
            return

        resolucao, segmentos, _duracao, banda, banda_e_media = video
        caminho_base = construir_caminho_base(pasta_destino, aula, idx, item["titulo"], resolucao)
        existente = ja_baixado(caminho_base)
        if existente:
            print(f"✔️ Já existe: {os.path.basename(existente)}")
            return
        print(f"⬇️ Baixando ({resolucao or 'resolução única'}): {os.path.basename(caminho_base)}")
        baixar_video_hls(sessao, segmentos, caminho_base, converter_mp4, banda, conexoes, banda_e_media)

    percorrer_videoaulas(driver, url_aulas, sessao, callback, resolucoes_prioridade, limite_aulas, limite_videos)
    return resultados


# ======= FLUXO PRINCIPAL =======
def quantidade_de_conexoes(valor):
    """
    Conversor do argparse: aceita de 1 a CONEXOES_MAXIMO conexões simultâneas.
    """
    numero = int(valor)
    if not 1 <= numero <= CONEXOES_MAXIMO:
        raise argparse.ArgumentTypeError(f"use um número de 1 a {CONEXOES_MAXIMO}")
    return numero


def ler_argumentos(argv=None):
    """
    Lê os argumentos de linha de comando. Os padrões vêm do .env.tutory ou das constantes do início do arquivo.
    """
    parser = argparse.ArgumentParser(
        description="Extrai a estrutura e a duração das videoaulas de um curso da Plataforma Tutory (CSV) "
                    "ou baixa as videoaulas em pastas por módulo e aula.",
        epilog='Exemplos:\n'
               '  python extrair_tempo_ou_baixar_videoaulas_tutory.py duracao --csv "Direito Constitucional.csv"\n'
               '  python extrair_tempo_ou_baixar_videoaulas_tutory.py download --url URL_DO_CURSO --pasta downloads\n'
               '  python extrair_tempo_ou_baixar_videoaulas_tutory.py duracao --limite-aulas 2 --limite-videos 3',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    adicionar_argumentos_comuns(
        parser,
        ajuda_modo="duracao (ou 1): salva a estrutura com as durações em CSV; "
                   "download (ou 2): baixa os vídeos. Se omitido, o script pergunta.",
        url_aulas=URL_AULAS, arquivo_saida=ARQUIVO_SAIDA, pasta_destino=PASTA_DESTINO,
        resolucoes_prioridade=RESOLUCOES_PRIORIDADE,
        ajuda_headless="executa o Chrome sem janela (uma verificação no login, se aparecer, "
                       "não poderá ser resolvida)",
    )
    parser.add_argument("--conexoes", type=quantidade_de_conexoes, default=CONEXOES_PADRAO,
                        help=f"segmentos de cada vídeo baixados ao mesmo tempo, de 1 a {CONEXOES_MAXIMO} "
                             f"(padrão: {CONEXOES_PADRAO}; use menos se o servidor começar a recusar)")
    parser.add_argument("--manter-ts", action="store_true",
                        help="não converte para .mp4 (mantém o .ts original, mesmo com ffmpeg instalado)")
    args = parser.parse_args(argv)
    conferir_resolucoes_do_env(parser, args, RESOLUCOES_PRIORIDADE, RESOLUCOES_TEXTO, ARQUIVO_ENV)
    return args


def main(argv=None):
    args = ler_argumentos(argv)

    modo = escolher_modo(args.modo, "Extrair a estrutura e a duração das videoaulas (CSV)",
                         f"Baixar todas as videoaulas (resolução preferida: {' > '.join(args.resolucoes)})")
    if modo is None:
        return

    if not USUARIO or not SENHA:
        avisar_credenciais_ausentes(ARQUIVO_ENV)
        return

    driver = iniciar_driver(headless=args.headless)
    try:
        if not realizar_login(driver, USUARIO, SENHA, args.url):
            print("❌ Falha no login. Encerrando.")
            return

        if modo == "duracao":
            # -------------------- OPÇÃO 1: DURAÇÃO ------------------------
            dados = coletar_aulas_e_videoaulas(driver, args.url, args.limite_aulas, args.limite_videos,
                                               args.resolucoes)
            print(f"🎥 {len(dados)} vídeos encontrados no total.")
            salvar_em_csv(args.csv, dados, header=["Módulo", "Aula", "Vídeo", "Videoaula", "Duração"])
        else:
            # -------------------- OPÇÃO 2: DOWNLOAD ------------------------
            videos = realizar_downloads(driver, args.url, args.pasta, args.resolucoes,
                                        args.limite_aulas, args.limite_videos,
                                        converter_mp4=not args.manter_ts, conexoes=args.conexoes)
            print(f"🎥 {len(videos)} vídeos processados no total.")
    finally:
        driver.quit()
        print("🔚 Processo finalizado.")


if __name__ == "__main__":
    main()
