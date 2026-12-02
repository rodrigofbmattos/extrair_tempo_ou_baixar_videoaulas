from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.remote.command import Command
from selenium.common.exceptions import (
    TimeoutException,
    NoAlertPresentException,
    UnexpectedAlertPresentException,
    JavascriptException,
    StaleElementReferenceException,
)

import argparse
import time
import re
import threading

import os
import requests
from urllib.parse import urlparse

import sys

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
# Configurações lidas do arquivo .env.estrategia, na pasta do script (veja o .env.estrategia.exemplo).
# Cada plataforma tem o seu arquivo (.env.estrategia, .env.tutory), para que um script
# nunca leia as configurações do outro.
ARQUIVO_ENV = carregar_configuracao(__file__, ".env.estrategia")
USUARIO = os.getenv("USUARIO")
SENHA = os.getenv("SENHA")

# URLs fixas da plataforma
URL_LOGIN = "https://perfil.estrategia.com/login?source=legado-polvo&target=https%3A%2F%2Fwww.estrategiaconcursos.com.br%2Faccounts%2Flogin%2F%3F"
BASE_SITE = "https://www.estrategiaconcursos.com.br"

# Valores padrão. Podem ser trocados no .env.estrategia (URL_AULAS, ARQUIVO_SAIDA, PASTA_DESTINO, RESOLUCOES)
# ou por argumentos de linha de comando, que têm prioridade. Veja: python extrair_tempo_ou_baixar_videoaulas_estrategia.py --help
# Exemplo de URL de um vídeo específico:
# https://www.estrategiaconcursos.com.br/app/dashboard/cursos/226024/aulas/2079761/videos/250666
URL_AULAS = os.getenv("URL_AULAS", "https://www.estrategiaconcursos.com.br/app/dashboard/cursos/230990/aulas")
ARQUIVO_SAIDA = os.getenv("ARQUIVO_SAIDA", "Banco de Dados.csv")
PASTA_DESTINO = os.getenv("PASTA_DESTINO", "downloads")
# Ordem de preferência das resoluções no download (a primeira disponível é usada)
# (RESOLUCOES vazio no arquivo de configuração vale como não definido.)
RESOLUCOES_TEXTO, RESOLUCOES_PRIORIDADE = resolucoes_do_env("1080p,720p,480p,360p")

# Seletores usados no script (centralizados para facilitar manutenção)
SELECTORES = {
    "email": [
        (By.NAME, "loginField"),
        (By.NAME, "login"),
        (By.NAME, "email"),
        (By.CSS_SELECTOR, "input[type='email']"),
        (By.ID, "email"),
    ],
    "senha": [
        (By.NAME, "passwordField"),
        (By.NAME, "password"),
        (By.CSS_SELECTOR, "input[type='password']"),
        (By.ID, "password"),
    ],
    "botao_continuar": [
        (By.CSS_SELECTOR, "button[type='submit']"),
        (By.XPATH, "//button[contains(., 'Continuar')]"),
        (By.XPATH, "//button[contains(., 'Entrar')]")
    ],
    "lista_videos": [
        ".StyledScrollbars.ListVideos-items a.VideoItem",
        ".ListVideos-items a.VideoItem",
        ".VideoItem"
    ],
    "video_player": ".video-react, video",
    "titulo_video": ".VideoItem-info-title",
    # Subtítulo da aula. Classes "sc-..." são geradas pelo styled-components e mudam a cada
    # deploy do site; por isso a antiga vem primeiro e é seguida por alternativas estruturais.
    "subtitulo_aula": [
        "p.sc-gZMcBi",
        "h2.SectionTitle + p",
        "h2.SectionTitle ~ p",
    ],
    # Seção que, ao ser clicada, mostra os links de download (localizada pelo texto visível)
    "secao_download": "//strong[contains(., 'Opções de download')]",
    # Links de download, em ordem de tentativa. Se nenhum funcionar, o script ainda procura
    # na página links cujo texto indique uma resolução (ex.: "720p").
    "links_download": [
        (By.CSS_SELECTOR, "div.sc-Rmtcm.cKiCd a.Button.-small"),  # seletor antigo (classe gerada)
        (By.XPATH, "//strong[contains(., 'Opções de download')]"
                   "/ancestor::*[.//a[@href and contains(@class, 'Button')]][1]"
                   "//a[@href and contains(@class, 'Button')]"),
    ],
}

# Reconhece resoluções como "720p", "1080p" ou "720 p" em textos e URLs
PADRAO_RESOLUCAO = re.compile(r"(\d{3,4})\s*p\b", re.IGNORECASE)

# ======= CONFIGURAÇÃO DO NAVEGADOR =======
def iniciar_driver(headless=False):
    """
    Inicializa o driver do Chrome com opções básicas.
    Em headless, algumas interações manuais podem falhar — usar com cautela.
    """
    options = webdriver.ChromeOptions()
    if headless:
        options.add_argument("--headless=new")  # modo invisível / cuidado com headless e interação manual
    options.add_argument("--start-maximized")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-blink-features=AutomationControlled")
    # Aceita automaticamente qualquer alerta (alert/confirm) que o site abrir sozinho, em qualquer
    # momento — por exemplo, o aviso do assistente virtual ("The virtual assistant you're trying
    # to interact with has not yet been deployed..."). Sem isso, o Selenium lança
    # UnexpectedAlertPresentException no próximo comando e o script é encerrado.
    options.set_capability("unhandledPromptBehavior", "accept")
    driver = webdriver.Chrome(options=options)
    proteger_contra_alertas(driver)
    return driver

def proteger_contra_alertas(driver, tentativas=3):
    """
    Segunda camada de proteção contra alertas inesperados do site.
    Em algumas versões do Chrome/ChromeDriver, um alerta que abre no meio de um comando ainda gera
    UnexpectedAlertPresentException, mesmo com unhandledPromptBehavior="accept". Aqui, todo comando
    enviado ao navegador passa por um "envoltório": se esse erro acontecer, o alerta é aceito
    e o comando é repetido (até `tentativas` vezes), em vez de encerrar o script.
    """
    execute_original = driver.execute

    def aceitar_alerta_aberto():
        try:
            execute_original(Command.W3C_ACCEPT_ALERT)
        except Exception:
            pass  # o alerta já tinha sido fechado

    def execute_com_alertas(driver_command, params=None):
        for _ in range(tentativas):
            try:
                return execute_original(driver_command, params)
            except UnexpectedAlertPresentException as e:
                texto = getattr(e, "alert_text", None) or "(sem texto)"
                print(f"⚠️ Alerta inesperado do site aceito automaticamente: {texto}")
                aceitar_alerta_aberto()
                time.sleep(0.5)
        return execute_original(driver_command, params)  # última tentativa: deixa o erro aparecer

    driver.execute = execute_com_alertas

# ======= FUNÇÕES AUXILIARES =======
def try_accept_alert(driver, short_wait=3):
    """
    Tenta aceitar alertas popup caso existam.
    Retorna True se algum alerta foi aceito.
    """
    try:
        WebDriverWait(driver, short_wait).until(EC.alert_is_present())
        alert = driver.switch_to.alert
        print(f"⚠️ Alerta detectado: {alert.text}")
        alert.accept()
        print("✅ Alerta fechado.")
        return True
    except (TimeoutException, NoAlertPresentException):
        return False
    except UnexpectedAlertPresentException:
        try:
            alert = driver.switch_to.alert
            print(f"⚠️ Alerta (catch): {alert.text}")
            alert.accept()
            return True
        except Exception:
            return False

def find_clickable(driver, locator_list, timeout=20):
    """
    Tenta encontrar o primeiro elemento clicável dentre vários seletores.
    Retorna o elemento ou None se não encontrado.
    """
    deadline = time.time() + timeout
    wait = WebDriverWait(driver, max(2, int(timeout // len(locator_list))))
    for by, sel in locator_list:
        try:
            element = wait.until(EC.element_to_be_clickable((by, sel)))
            return element
        except Exception:
            if time.time() > deadline:
                break
            continue
    return None

def limpar_popups_ou_overlays(driver):
    """
    Remove pop-ups ou overlays que possam bloquear cliques durante a execução.
    - Widgets conhecidos (getsitecontrol) são sempre removidos.
    - Elementos genéricos (.modal, .overlay, .popup, newsletter, cookies) só são removidos se
      estiverem sobrepostos à página (position fixed/sticky) e NÃO contiverem o player de vídeo,
      a lista de aulas/vídeos ou as opções de download.
    Retorna a quantidade de elementos removidos.
    """
    try:
        removidos = driver.execute_script("""
            let removidos = 0;
            const conhecidos = 'getsitecontrol-widget, iframe[src*="getsitecontrol"], .gsc-popup';
            document.querySelectorAll(conhecidos).forEach(e => { e.remove(); removidos++; });

            const genericos = '.modal, .overlay, .popup, [id*="newsletter"], [class*="modal"], ' +
                              '[id*="cookie"], [class*="cookie"]';
            const protegido = e =>
                e.querySelector('video, .video-react, a.VideoItem, a.Collapse-header') ||
                e.closest('.video-react') ||
                (e.textContent || '').includes('Opções de download');

            document.querySelectorAll(genericos).forEach(e => {
                if (!e.isConnected || protegido(e)) return;
                const pos = getComputedStyle(e).position;
                if (pos === 'fixed' || pos === 'sticky') { e.remove(); removidos++; }
            });
            return removidos;
        """)
    except JavascriptException:
        removidos = 0
    time.sleep(0.3)
    return removidos

# ======= FUNÇÕES PRINCIPAIS =======
def aguardar_resolucao_manual_captcha(enter_event):
    """
    Função que espera o usuário resolver o CAPTCHA manualmente no navegador.
    O usuário pode clicar no botão 'Continuar' no navegador para avançar,
    ou apertar Enter aqui no terminal para continuar o fluxo.
    """
    input("⚠️ CAPTCHA detectado! Resolva-o manualmente no navegador.\n"
          "Quando terminar, clique em 'Continuar' no navegador ou aperte Enter aqui para continuar...\n")
    enter_event.set()

def realizar_login(driver, usuario, senha):
    """
    Realiza o login no site com o usuário e senha fornecidos.
    Lida com CAPTCHA caso apareça, esperando clique manual no botão 'Continuar' após resolver.
    """
    print("🔐 Iniciando processo de login...")
    driver.get(URL_LOGIN)
    time.sleep(0.5)
    try_accept_alert(driver, short_wait=5)

    # Preencher email
    email_input = find_clickable(driver, SELECTORES["email"], timeout=15)
    if email_input:
        email_input.clear()
        email_input.send_keys(usuario)
        print("✅ Email preenchido.")
    else:
        print("❌ Não encontrei o campo de e-mail automaticamente. Tente preencher manualmente.")
        return False

    # Preencher senha
    senha_input = find_clickable(driver, SELECTORES["senha"], timeout=10)
    if senha_input:
        try:
            senha_input.clear()
            senha_input.send_keys(senha)
            print("🔑 Senha preenchida.")
        except Exception:
            try:
                email_input.send_keys(Keys.TAB)
                time.sleep(0.3)
                driver.switch_to.active_element.send_keys(senha)
                print("🔑 Senha preenchida via TAB.")
            except Exception:
                print("⚠️ Não consegui preencher o campo senha automaticamente.")
                return False
    else:
        print("⚠️ Não localizei o campo de senha automaticamente. Digite manualmente.")
        return False

    # Clicar automaticamente no botão Continuar (primeiro clique)
    continuar_btn = find_clickable(driver, SELECTORES["botao_continuar"], timeout=5)
    if continuar_btn:
        continuar_btn.click()
        print("▶️ Botão 'Continuar' clicado automaticamente.")
    else:
        print("⚠️ Botão 'Continuar' não encontrado. Clique manualmente no navegador.")

        # Tenta localizar o botão "Continuar" na página pelo seletor (ajuste o seletor conforme seu caso)
        while True:
            btn = find_clickable(driver, SELECTORES["botao_continuar"], timeout=2)
            if btn:
                # Verifica se o botão está invisível ou desabilitado
                # Se sim, presumimos que ele foi clicado e a página avançou
                if not btn.is_displayed() or not btn.is_enabled():
                    print("▶️ Botão 'Continuar' foi clicado (não visível/ativado). Avançando...")
                    break
            else:
                # Caso o botão não seja encontrado (por exemplo, desapareceu da página),
                # também consideramos que foi clicado e avançamos
                print("▶️ Botão 'Continuar' desapareceu da página. Avançando...")
                break

            # Aguarda meio segundo antes de tentar novamente para não sobrecarregar o CPU
            time.sleep(0.5)

    # Dá um tempo para a página carregar o CAPTCHA (se houver)
    time.sleep(3)

    # Detectar se captcha apareceu
    captcha_iframes = driver.find_elements(By.CSS_SELECTOR, "iframe[src*='recaptcha']")
    if captcha_iframes:
        enter_event = threading.Event()
        thread = threading.Thread(target=aguardar_resolucao_manual_captcha, args=(enter_event,), daemon=True)
        thread.start()

        # print("⚠️ CAPTCHA detectado! Resolva-o no navegador.")

        url_antes = driver.current_url

        ultimo_aviso = 0
        while True:
            # Enter no terminal sempre encerra a espera (mesmo que o iframe do reCAPTCHA continue na página)
            if enter_event.is_set():
                print("▶️ Enter pressionado no terminal. Continuando fluxo.")
                break

            # Verificação rápida de alertas (espera curta para não travar o laço)
            try_accept_alert(driver, short_wait=1)

            # Verifica se a URL mudou (assumindo avanço)
            if driver.current_url != url_antes:
                print("▶️ URL mudou após CAPTCHA, assumindo que avançou.")
                break

            # Verifica se o iframe do reCAPTCHA ainda está na página (captcha não resolvido)
            captchas = driver.find_elements(By.CSS_SELECTOR, "iframe[src*='recaptcha']")
            if captchas:
                if time.time() - ultimo_aviso > 10:  # avisa a cada 10 s, sem poluir o terminal
                    print("⏳ Aguardando resolução do CAPTCHA...")
                    ultimo_aviso = time.time()
                time.sleep(1)
                continue
            
            # Usado para cobrir o caso em que o CAPTCHA é resolvido mas a URL não muda imediatamente
            # Tenta achar algum botão continuar entre todos os seletores possíveis
            btn = None
            for by, sel in SELECTORES["botao_continuar"]:
                try:
                    candidate = driver.find_element(by, sel)
                    if candidate.is_displayed() and candidate.is_enabled():
                        btn = candidate
                        break
                except Exception:
                    continue

            if btn:
                print("▶️ Botão 'Continuar' reapareceu após CAPTCHA. Por favor, clique nele ou aperte Enter.")
                while True:
                    try:
                        # Recheca se o botão ainda está clicável
                        candidate_check = driver.find_element(by, sel)
                        if not candidate_check.is_displayed() or not candidate_check.is_enabled():
                            print("▶️ Detectado clique no botão 'Continuar' após CAPTCHA.")
                            break
                    except Exception:
                        print("▶️ Botão 'Continuar' sumiu após CAPTCHA (clicado).")
                        break

                    if enter_event.is_set():
                        print("▶️ Enter pressionado no terminal. Continuando fluxo.")
                        break

                    time.sleep(0.3)
                break
            else:
                print("⏳ Botão 'Continuar' não encontrado ainda, aguardando...")
                time.sleep(1)

            if enter_event.is_set():
                print("▶️ Enter pressionado no terminal. Continuando fluxo.")
                break
    else:
        print("✅ Nenhum CAPTCHA detectado, seguindo fluxo...")

    try_accept_alert(driver, short_wait=6)
    return True

def eh_url_do_estrategia(url):
    """
    Retorna True se a URL é do site do Estratégia Concursos (com ou sem "www").
    """
    dominio = urlparse(url or "").netloc.lower()
    dominio_base = urlparse(BASE_SITE).netloc.lower().removeprefix("www.")
    return dominio == dominio_base or dominio.endswith("." + dominio_base)

def mesma_pagina(url_a, url_b):
    """
    Compara duas URLs pelo domínio e pelo caminho, ignorando "/" no final, parâmetros (?…) e âncoras (#…).
    """
    a, b = urlparse(url_a or ""), urlparse(url_b or "")
    return (a.netloc.lower(), a.path.rstrip("/")) == (b.netloc.lower(), b.path.rstrip("/"))

def garantir_pagina_aulas(driver, url_aulas=URL_AULAS):
    """
    Garante que estamos na página de aulas do curso pedido (url_aulas), navegando para ela sempre
    que a página atual for outra — inclusive a página de aulas de outro curso, que o site pode
    abrir sozinho depois do login.
    """
    try:
        current_url = driver.current_url
    except Exception:
        current_url = ""

    if not mesma_pagina(current_url, url_aulas):
        print("🔎 Indo para a URL das aulas...")
        driver.get(url_aulas)
        try_accept_alert(driver, short_wait=5)
        time.sleep(2)

def titulo_do_video(video_el):
    """
    Lê o título de um item de vídeo (com fallback para o texto do próprio elemento).
    """
    try:
        titulo = video_el.find_element(By.CSS_SELECTOR, SELECTORES["titulo_video"]).text.strip()
    except Exception:
        try:
            titulo = video_el.text.strip()
        except Exception:
            titulo = ""
    return titulo or "(sem título)"

def _videos_visiveis(driver):
    """
    Retorna os itens de vídeo visíveis no DOM atual (os da aula que está expandida).
    """
    lista_css = ",".join(SELECTORES["lista_videos"])
    visiveis = []
    for el in driver.find_elements(By.CSS_SELECTOR, lista_css):
        try:
            if el.is_displayed():
                visiveis.append(el)
        except StaleElementReferenceException:
            continue
    return visiveis

def coletar_lista_videos(driver, timeout=20):
    """
    Coleta os títulos e elementos dos vídeos visíveis na página.
    Retorna lista de tuplas (titulo, elemento) — vazia se nenhum vídeo aparecer.
    """
    print("⏳ Coletando lista de vídeos na página...")
    try:
        WebDriverWait(driver, timeout).until(lambda d: len(_videos_visiveis(d)) > 0)
        time.sleep(1)  # dá tempo para a lista terminar de renderizar
        elementos_video = _videos_visiveis(driver)
    except TimeoutException:
        elementos_video = []
    videos = [(titulo_do_video(el), el) for el in elementos_video]
    print(f"🎥 {len(videos)} vídeos encontrados.")
    return videos

def obter_aulas(driver):
    """
    Retorna os cabeçalhos (abas) das aulas presentes no DOM atual.
    """
    return driver.find_elements(By.CSS_SELECTOR, "a.Collapse-header")

def obter_aula(driver, indice_aula):
    """
    Busca novamente no DOM atual a aula de posição indice_aula (ou None).
    """
    aulas = obter_aulas(driver)
    return aulas[indice_aula] if indice_aula < len(aulas) else None

def obter_video_por_indice(driver, indice_aula, indice_video, tentativas=3):
    """
    Busca novamente no DOM atual o vídeo de posição indice_video da aula indice_aula.
    Evita StaleElementReferenceException depois de driver.back(): se a aba da aula
    tiver sido fechada na volta, ela é expandida de novo.
    Retorna o elemento ou None se não for possível localizá-lo.
    """
    def lista_suficiente(d):
        videos = _videos_visiveis(d)
        return videos if len(videos) > indice_video else False

    for _ in range(tentativas):
        try:
            try:
                videos = WebDriverWait(driver, 3).until(lista_suficiente)
            except TimeoutException:
                # A aba da aula está fechada: expande de novo
                aula = obter_aula(driver, indice_aula)
                if aula is None:
                    return None
                fechar_modal_se_existir(driver)
                clicar_elemento_com_rolagem(driver, aula, espera_clicavel=True, sleep_apos=1, ajuste_rolagem=-100)
                videos = WebDriverWait(driver, 10).until(lista_suficiente)
            return videos[indice_video]
        except (StaleElementReferenceException, TimeoutException):
            time.sleep(1)
    return None

def extrair_duracao_video(driver, video_el):
    """
    Abre o vídeo clicando no elemento, espera o player carregar, toca o vídeo mudo,
    extrai a duração e volta para a lista.
    Retorna duração formatada (hh:mm:ss) ou mensagem de erro.
    """
    try:
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", video_el)
        WebDriverWait(driver, 5).until(EC.element_to_be_clickable(video_el)).click()
    except Exception:
        return "ERRO AO ABRIR"

    try:
        WebDriverWait(driver, 15).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, SELECTORES["video_player"]))
        )
    except TimeoutException:
        driver.back()
        return "SEM PLAYER"

    try:
        # Força o vídeo a tocar mudo para carregar os metadados
        driver.execute_script("""
            var v=document.querySelector('video');
            if(v){
                v.muted = true;
                v.play().catch(()=>{});
            }
        """)

        # Espera até que a duração esteja disponível
        start_time = time.time()
        duracao = None
        while time.time() - start_time < 30:
            duracao = driver.execute_script("""
                var v=document.querySelector('video');
                if(v && typeof v.duration === 'number' && isFinite(v.duration) && v.duration > 0){
                    return v.duration;
                }
                return null;
            """)
            if duracao:
                break
            time.sleep(0.2)

        driver.back()
        return format_seconds_to_hhmmss(duracao) if duracao else "DURAÇÃO N/D"
    except Exception:
        driver.back()
        return "ERRO AO PEGAR DURAÇÃO"

def fechar_modal_se_existir(driver):
    """
    Fecha o modal 'beamerPushModalContent' se ele estiver presente na tela.
    """
    try:
        modal = WebDriverWait(driver, 2).until(
            EC.presence_of_element_located((By.ID, "beamerPushModalContent"))
        )
        fechar_btn = modal.find_element(By.TAG_NAME, "button")
        driver.execute_script("arguments[0].click();", fechar_btn)
        WebDriverWait(driver, 5).until(
            EC.invisibility_of_element_located((By.ID, "beamerPushModalContent"))
        )
        print("ℹ️ Modal fechado com sucesso.")
    except Exception:
        pass  # Modal não estava aberto

def clicar_elemento_com_rolagem(driver, elemento, espera_clicavel=True, sleep_apos=1, ajuste_rolagem=-100):
    """
    Rola a página para o elemento, ajusta para evitar sobreposição,
    espera até o elemento estar clicável (opcional),
    e tenta clicar no elemento (com fallback para JS click).
    Por fim, espera o tempo sleep_apos.
    """
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", elemento)
    driver.execute_script(f"window.scrollBy(0, {ajuste_rolagem});")  # Ajusta rolagem vertical
    time.sleep(0.5)

    if espera_clicavel:
        try:
            WebDriverWait(driver, 5).until(
                lambda d: elemento.is_displayed() and elemento.is_enabled()
            )
        except TimeoutException:
            href = elemento.get_attribute("href") if elemento else "unknown"
            print(f"⚠️ Timeout esperando elemento clicável: {href}")

    try:
        elemento.click()
    except Exception:
        driver.execute_script("arguments[0].click();", elemento)

    time.sleep(sleep_apos)

# ========= FUNÇÕES NOVAS PARA EVITAR REPETIÇÃO =========
def obter_titulo_e_subtitulo(aula):
    """
    Extrai título e subtítulo da aula (com fallback para evitar erro).
    O subtítulo é procurado com os seletores de SELECTORES["subtitulo_aula"], em ordem.
    """
    try:
        titulo = aula.find_element(By.CSS_SELECTOR, "h2.SectionTitle").text.strip()
    except Exception:
        titulo = "(Sem título)"

    subtitulo = ""
    for seletor in SELECTORES["subtitulo_aula"]:
        try:
            for el in aula.find_elements(By.CSS_SELECTOR, seletor):
                texto = el.text.strip()
                if texto and texto != titulo:
                    subtitulo = texto
                    break
        except Exception:
            continue
        if subtitulo:
            break
    return titulo, subtitulo

def processar_aula(driver, indice_aula, callback_video, limite_videos=None):
    """
    Processa a aula de posição indice_aula: expande a aba, coleta os vídeos e executa um callback em cada vídeo.
    Se limite_videos for informado, processa só os N primeiros vídeos da aula (útil para testes).
    O callback recebe (idx, titulo_video, elemento_video, titulo_aula, subtitulo_aula, total_videos);
    elemento_video é None quando o vídeo não pôde ser localizado.
    Aula e vídeos são buscados de novo no DOM a cada passo para evitar referências "velhas" (stale)
    depois de driver.back().
    """
    aula = obter_aula(driver, indice_aula)
    if aula is None:
        print(f"⚠️ Aula {indice_aula + 1} não encontrada na página.")
        return

    titulo_aula, subtitulo_aula = obter_titulo_e_subtitulo(aula)
    print(f"📖 {titulo_aula}")
    print(f"📝 {subtitulo_aula}")

    # Fecha modal se aparecer
    fechar_modal_se_existir(driver)

    # Expande a aba da aula
    clicar_elemento_com_rolagem(driver, aula, espera_clicavel=True, sleep_apos=1, ajuste_rolagem=-100)

    # Guarda só os títulos; os elementos são buscados de novo a cada vídeo
    titulos_videos = [titulo for titulo, _ in coletar_lista_videos(driver)]
    total_videos = len(titulos_videos)
    if limite_videos is not None and total_videos > limite_videos:
        print(f"ℹ️ Limite ativo: processando {limite_videos} de {total_videos} vídeos desta aula.")
        titulos_videos = titulos_videos[:limite_videos]

    for idx, titulo in enumerate(titulos_videos, start=1):
        video_el = obter_video_por_indice(driver, indice_aula, idx - 1)
        if video_el is None:
            print(f"⚠️ Não consegui localizar o vídeo {idx}/{total_videos}: {titulo}")
        callback_video(idx, titulo, video_el, titulo_aula, subtitulo_aula, total_videos)

    # Fecha a aba após processar (só se ela ainda estiver aberta, para não reabri-la)
    try:
        if _videos_visiveis(driver):
            aula = obter_aula(driver, indice_aula)
            if aula is not None:
                clicar_elemento_com_rolagem(driver, aula, espera_clicavel=False, sleep_apos=0.5, ajuste_rolagem=-100)
    except StaleElementReferenceException:
        pass

def quantidade_de_aulas(driver, limite_aulas=None):
    """
    Retorna quantas aulas devem ser processadas, respeitando limite_aulas (se informado).
    """
    total_aulas = len(obter_aulas(driver))
    if limite_aulas is not None and total_aulas > limite_aulas:
        print(f"ℹ️ Limite ativo: processando {limite_aulas} de {total_aulas} aulas.")
        return limite_aulas
    return total_aulas

def coletar_aulas_e_videoaulas(driver, limite_aulas=None, limite_videos=None):
    """
    Coleta as aulas (abas) e suas videoaulas com duração.
    limite_aulas / limite_videos restringem a quantidade processada (útil para testes).
    Retorna lista de tuplas: (titulo_aula, subtitulo_aula, numero_video, titulo_video, duracao).
    """
    resultado = []
    total_aulas = quantidade_de_aulas(driver, limite_aulas)

    def callback(idx, titulo, video_el, titulo_aula, subtitulo_aula, total_videos):
        if video_el is None:
            duracao = "ERRO AO LOCALIZAR"
        else:
            duracao = extrair_duracao_video(driver, video_el)
        print(f"   🕒 Vídeo {idx}/{total_videos}: {titulo} - {duracao}")
        resultado.append((titulo_aula, subtitulo_aula, idx, titulo, duracao))

    for indice_aula in range(total_aulas):
        processar_aula(driver, indice_aula, callback, limite_videos)

    return resultado

def construir_nome_arquivo(titulo_aula, subtitulo_aula, idx, titulo_video, url, resolucao,
                           pasta=PASTA_DESTINO, limite_caminho=250):
    """
    Gera um nome de arquivo válido no Windows com base no título da aula e do vídeo:
    remove caracteres inválidos e de controle (como quebras de linha), normaliza os espaços,
    omite a resolução quando ela é desconhecida e encurta o nome para que o caminho completo
    não passe do limite de 260 caracteres do Windows.
    """
    base = limpar_nome(f"{titulo_aula} - {subtitulo_aula} - Vídeo {idx:02d} - {titulo_video}", limite=0)

    sufixo_resolucao = f" ({resolucao})" if resolucao else ""
    ext = os.path.splitext(urlparse(url).path)[1] or ".mp4"

    espaco_disponivel = limite_caminho - len(os.path.abspath(pasta)) - 1 - len(sufixo_resolucao) - len(ext)
    if len(base) > espaco_disponivel:
        base = base[:max(espaco_disponivel, 20)]
    base = base.rstrip(". ")  # o Windows não aceita nome terminado em ponto ou espaço

    return base + sufixo_resolucao + ext

def _resolucao_do_texto(texto):
    """
    Retorna a resolução (ex.: "720p") encontrada no texto, ou None.
    """
    m = PADRAO_RESOLUCAO.search(texto or "")
    return f"{m.group(1)}p" if m else None

def _coletar_links_download(driver):
    """
    Retorna lista de (resolucao, href) dos links de download da página.
    Tenta os seletores de SELECTORES["links_download"] em ordem; como última alternativa,
    procura em toda a página links cujo texto indique uma resolução (ex.: "720p").
    """
    estrategias = [(by, sel, False) for by, sel in SELECTORES["links_download"]]
    estrategias.append((By.CSS_SELECTOR, "a[href]", True))  # exige resolução no texto

    for by, sel, exige_resolucao_no_texto in estrategias:
        try:
            elementos = driver.find_elements(by, sel)
        except Exception:
            continue
        links = []
        for el in elementos:
            try:
                href = el.get_attribute("href")
                texto = el.text.strip().lower()
            except StaleElementReferenceException:
                continue
            if not href:
                continue
            resolucao = _resolucao_do_texto(texto)
            if exige_resolucao_no_texto and not resolucao:
                continue
            links.append((resolucao or _resolucao_do_texto(href), href))
        if links:
            return links
    return []

def obter_link_download_preferido(driver, resolucoes_prioridade=RESOLUCOES_PRIORIDADE, timeout=10):
    """
    Abre as "Opções de download" (se preciso) e retorna (resolucao, href) do primeiro link disponível
    na ordem de resolucoes_prioridade (padrão: RESOLUCOES do .env.estrategia ou 1080p > 720p > 480p > 360p).
    Se nenhuma dessas existir, retorna o primeiro link válido.
    """
    try:
        # Seção "Opções de download", localizada pelo texto (não depende de classes geradas)
        secao_download = WebDriverWait(driver, timeout).until(
            EC.element_to_be_clickable((By.XPATH, SELECTORES["secao_download"]))
        )
    except TimeoutException:
        print("⚠️ Seção 'Opções de download' não encontrada.")
        return None, None

    links = _coletar_links_download(driver)
    if not links:
        # Só clica se os links ainda não estiverem disponíveis
        try:
            secao_download.click()
        except Exception:
            driver.execute_script("arguments[0].click();", secao_download)
        try:
            links = WebDriverWait(driver, timeout).until(lambda d: _coletar_links_download(d) or False)
        except TimeoutException:
            links = []

    # Tenta pegar o primeiro link disponível de acordo com a prioridade
    for resolucao in resolucoes_prioridade:
        for resolucao_link, href in links:
            if resolucao_link == resolucao:
                print(f"🎯 Link encontrado com resolução/prioridade {resolucao}")
                return resolucao, href

    # Se não encontrar nenhum link com as resoluções prioritárias, retorna o primeiro link válido
    if links:
        primeira_resolucao, primeiro_href = links[0]
        print(f"⚠️ Nenhum link nas resoluções preferidas. Usando: {primeira_resolucao}, que é o primeiro link válido.")
        return primeira_resolucao, primeiro_href

    print("❌ Nenhum link disponível.")
    return None, None

def criar_sessao_http(driver):
    """
    Cria uma requests.Session com os cookies, o User-Agent e o Referer do navegador logado,
    para que os downloads continuem funcionando se o servidor passar a exigir a sessão do usuário.
    Cada cookie mantém seu domínio, então só é enviado ao site que o criou.
    """
    sessao = requests.Session()
    try:
        sessao.headers["User-Agent"] = driver.execute_script("return navigator.userAgent;")
        sessao.headers["Referer"] = driver.current_url
    except Exception:
        pass
    try:
        for cookie in driver.get_cookies():
            sessao.cookies.set(
                cookie["name"], cookie["value"],
                domain=cookie.get("domain"), path=cookie.get("path", "/"),
            )
    except Exception:
        pass
    return sessao

def obter_tamanho_remoto(url, sessao=None):
    """
    Retorna o tamanho (em bytes) informado pelo servidor para a URL, ou None se não for possível saber.
    Usa GET em modo stream (sem baixar o corpo), pois alguns links assinados não aceitam HEAD.
    """
    try:
        with (sessao or requests).get(url, stream=True, timeout=30) as resposta:
            resposta.raise_for_status()
            if resposta.headers.get("content-encoding"):
                return None
            tamanho = int(resposta.headers.get("content-length", 0))
            return tamanho or None
    except Exception:
        return None

def arquivo_completo(caminho_arquivo, url, sessao=None):
    """
    Verifica se um arquivo já existente tem o mesmo tamanho do arquivo no servidor.
    Se o tamanho remoto não puder ser obtido, considera o arquivo completo.
    """
    tamanho_remoto = obter_tamanho_remoto(url, sessao)
    if tamanho_remoto is None:
        return True
    return os.path.getsize(caminho_arquivo) == tamanho_remoto

def baixar_arquivo(url, caminho_arquivo, sessao=None):
    """
    Faz o download via requests, com contagem progressiva de porcentagem.
    O conteúdo é gravado primeiro em "<nome>.part" e só é renomeado para o nome final quando
    o download termina completo — assim um download interrompido nunca é confundido com um
    arquivo já baixado.
    Se sessao (requests.Session) for informada, o download usa os cookies do navegador.
    Retorna True se o download foi concluído com sucesso.
    """
    caminho_temporario = caminho_arquivo + ".part"
    try:
        with (sessao or requests).get(url, stream=True, timeout=60) as resposta:
            resposta.raise_for_status()

            tamanho_total_bytes = int(resposta.headers.get('content-length', 0))
            comprimido = bool(resposta.headers.get('content-encoding'))
            tamanho_bloco = 1024 * 1024  # 1MB
            total_bytes_baixados = 0
            tempo_inicio = time.time()

            # Tamanho total informado pelo servidor (texto exibido ao lado do tamanho baixado)
            if tamanho_total_bytes and not comprimido:
                texto_total = formatar_tamanho(tamanho_total_bytes)
                print(f"📦 Tamanho do arquivo: {texto_total}")
            else:
                # Com compressão, o content-length não corresponde ao tamanho final do arquivo
                tamanho_total_bytes = 0
                texto_total = "tamanho desconhecido"
                print("📦 Tamanho do arquivo: desconhecido (o servidor não informou)")

            # Faz o download do arquivo, iterando em blocos (bloco) de até 1MB cada (tamanho_bloco)
            with open(caminho_temporario, "wb") as arquivo:
                for bloco in resposta.iter_content(chunk_size=tamanho_bloco):
                    if bloco:
                        arquivo.write(bloco)
                        total_bytes_baixados += len(bloco)
                        porcentagem = (total_bytes_baixados / tamanho_total_bytes) * 100 if tamanho_total_bytes else 0
                        texto_porcentagem = f"{porcentagem:.2f}% " if tamanho_total_bytes else ""

                        # Tempo decorrido e velocidade média
                        tempo_decorrido = time.time() - tempo_inicio
                        minutos = int(tempo_decorrido // 60)
                        segundos = int(tempo_decorrido % 60)
                        tempo_formatado = f"{minutos:02d}:{segundos:02d}"
                        velocidade_media = (total_bytes_baixados / 1024 / 1024) / tempo_decorrido if tempo_decorrido > 0 else 0

                        # Atualiza a linha com o progresso
                        sys.stdout.write(
                            f"\r⬇️ Download: {texto_porcentagem}"
                            f"({formatar_tamanho(total_bytes_baixados)} de {texto_total}) "
                            f"[{tempo_formatado}, {velocidade_media:.2f}MB/s]   "
                        )
                        sys.stdout.flush()

        # Confere se veio tudo (quando o servidor informa o tamanho)
        if tamanho_total_bytes and not comprimido and total_bytes_baixados != tamanho_total_bytes:
            raise IOError(f"download incompleto ({total_bytes_baixados} de {tamanho_total_bytes} bytes)")

        os.replace(caminho_temporario, caminho_arquivo)
        print(f"\n✅ Download concluído: {os.path.basename(caminho_arquivo)}")
        return True

    except Exception as e:
        print(f"\n❌ Erro ao baixar: {e}")
        remover_se_existir(caminho_temporario)
        return False

def realizar_downloads(driver, pasta_destino=PASTA_DESTINO, resolucoes_prioridade=RESOLUCOES_PRIORIDADE,
                       limite_aulas=None, limite_videos=None):
    """
    Percorre as aulas e baixa os vídeos em pasta_destino, escolhendo a resolução pela ordem
    de resolucoes_prioridade (padrão: RESOLUCOES do .env.estrategia ou 1080p > 720p > 480p > 360p).
    limite_aulas / limite_videos restringem a quantidade processada (útil para testes).
    Retorna uma lista de vídeos processados para permitir contagem fora da função.
    """
    print("📥 Iniciando processo de download das videoaulas...")

    os.makedirs(pasta_destino, exist_ok=True)
    total_aulas = quantidade_de_aulas(driver, limite_aulas)

    resultados = []  # lista para acumular vídeos processados

    def callback(idx, titulo, video_el, titulo_aula, subtitulo_aula, total_videos):
        # salva info do vídeo processado
        resultados.append((titulo_aula, subtitulo_aula, idx, titulo))

        print(f"▶️ {idx}/{total_videos} - {titulo}")
        if video_el is None:
            print("❌ Vídeo não localizado na página. Pulando.")
            return

        clicar_elemento_com_rolagem(driver, video_el, espera_clicavel=True)

        # Remove pop-ups ou overlays conhecidos (Neste caso, remover o pop-up de aceitação de cookies)
        limpar_popups_ou_overlays(driver)

        resolucao, url = obter_link_download_preferido(driver, resolucoes_prioridade)
        if url:
            sessao = criar_sessao_http(driver)  # cookies atualizados do navegador logado
            nome_arquivo = construir_nome_arquivo(titulo_aula, subtitulo_aula, idx, titulo, url, resolucao,
                                                  pasta=pasta_destino)
            caminho = os.path.join(pasta_destino, nome_arquivo)

            if os.path.exists(caminho) and arquivo_completo(caminho, url, sessao):
                print(f"✔️ Já existe: {nome_arquivo}")
            else:
                if os.path.exists(caminho):
                    print(f"⚠️ Arquivo existente está incompleto, baixando novamente: {nome_arquivo}")
                else:
                    print(f"⬇️ Baixando: {nome_arquivo}")
                baixar_arquivo(url, caminho, sessao)
        else:
            print("❌ Nenhum link de vídeo encontrado.")

        driver.back()

    for indice_aula in range(total_aulas):
        processar_aula(driver, indice_aula, callback, limite_videos)

    return resultados

# ======= FLUXO PRINCIPAL =======
def ler_argumentos(argv=None):
    """
    Lê os argumentos de linha de comando. Os padrões vêm do .env.estrategia ou das constantes do início do arquivo.
    """
    parser = argparse.ArgumentParser(
        description="Extrai a duração das videoaulas de um curso (CSV) ou baixa as videoaulas.",
        epilog='Exemplos:\n'
               '  python extrair_tempo_ou_baixar_videoaulas_estrategia.py duracao --csv "Banco de Dados.csv"\n'
               '  python extrair_tempo_ou_baixar_videoaulas_estrategia.py download --url URL_DO_CURSO --pasta downloads\n'
               '  python extrair_tempo_ou_baixar_videoaulas_estrategia.py duracao --limite-aulas 2 --limite-videos 3',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    adicionar_argumentos_comuns(
        parser,
        ajuda_modo="duracao (ou 1): salva as durações em CSV; download (ou 2): baixa os vídeos. "
                   "Se omitido, o script pergunta.",
        url_aulas=URL_AULAS, arquivo_saida=ARQUIVO_SAIDA, pasta_destino=PASTA_DESTINO,
        resolucoes_prioridade=RESOLUCOES_PRIORIDADE,
        ajuda_headless="executa o Chrome sem janela (o CAPTCHA, se aparecer, não poderá ser resolvido)",
    )
    args = parser.parse_args(argv)
    conferir_resolucoes_do_env(parser, args, RESOLUCOES_PRIORIDADE, RESOLUCOES_TEXTO, ARQUIVO_ENV)

    # A URL do curso precisa ser do Estratégia: sem isso, o script faria o login aqui e depois
    # navegaria para outro site (por exemplo, uma URL da Tutory) e não encontraria nenhuma aula.
    if not eh_url_do_estrategia(args.url):
        parser.exit(2, f"❌ A URL do curso não é do Estratégia Concursos: {args.url}\n"
                       f"   Confira o --url ou a URL_AULAS do {os.path.basename(ARQUIVO_ENV)}.\n")
    return args

def main(argv=None):
    args = ler_argumentos(argv)

    modo = escolher_modo(args.modo, "Extrair duração das videoaulas",
                         f"Baixar todas as videoaulas (resolução preferida: {' > '.join(args.resolucoes)})")
    if modo is None:
        return

    if not USUARIO or not SENHA:
        avisar_credenciais_ausentes(ARQUIVO_ENV)
        return

    driver = iniciar_driver(headless=args.headless)

    try:
        sucesso_login = realizar_login(driver, USUARIO, SENHA)
        if not sucesso_login:
            print("❌ Falha no login. Encerrando.")
            return

        garantir_pagina_aulas(driver, args.url)
        time.sleep(3)

        if modo == "duracao":
            # -------------------- OPÇÃO 1: DURAÇÃO ------------------------
            # Coleta a estrutura hierárquica: aulas e videoaulas com durações
            aulas_e_videoaulas = coletar_aulas_e_videoaulas(driver, args.limite_aulas, args.limite_videos)

            total_videos = len(aulas_e_videoaulas)
            print(f"🎥 {total_videos} vídeos encontrados no total.")

            salvar_em_csv(args.csv, aulas_e_videoaulas, header=["Aula", "Subtítulo", "Vídeo", "Videoaula", "Duração"])

        else:
            # -------------------- OPÇÃO 2: DOWNLOAD ------------------------
            # Realiza o download das videoaulas de acordo com a estrutura hierárquica: aulas e videoaulas
            videos_baixados = realizar_downloads(driver, args.pasta, args.resolucoes,
                                                 args.limite_aulas, args.limite_videos)

            total_videos = len(videos_baixados)
            print(f"🎥 {total_videos} vídeos processados no total.")

    finally:
        driver.quit()
        print("🔚 Processo finalizado.")


if __name__ == "__main__":
    main()
