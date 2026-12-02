"""
Funções compartilhadas pelos scripts de videoaulas:
- extrair_tempo_ou_baixar_videoaulas_estrategia.py (Estratégia Concursos)
- extrair_tempo_ou_baixar_videoaulas_tutory.py (Plataforma Tutory)

Aqui fica só o que é igual nas duas plataformas: leitura da configuração (.env.<plataforma>),
linha de comando, menu, CSV e formatação de tempo, tamanho e nomes de arquivo. O que depende
do site (login, leitura das aulas, download) continua no script de cada plataforma.
"""

import argparse
import csv
import os
import re

from dotenv import load_dotenv


# ======= CONFIGURAÇÃO (.env.<plataforma>) =======
def carregar_configuracao(arquivo_script, nome_env):
    """
    Carrega o arquivo de configuração `nome_env` (ex.: ".env.tutory") da pasta do script e
    retorna o caminho completo dele. Cada plataforma tem o seu arquivo, para que um script
    nunca leia as configurações do outro.
    """
    caminho = os.path.join(os.path.dirname(os.path.abspath(arquivo_script)), nome_env)
    load_dotenv(caminho)
    return caminho


def resolucoes_do_env(padrao):
    """
    Lê RESOLUCOES da configuração (vazio vale como não definido) e retorna (texto, lista),
    por exemplo ("1080p,720p", ["1080p", "720p"]). O texto é conferido depois, em
    conferir_resolucoes_do_env, para que um erro de digitação não passe despercebido.
    """
    texto = os.getenv("RESOLUCOES") or padrao
    return texto, [r.strip().lower() for r in texto.split(",") if r.strip()]


def avisar_credenciais_ausentes(arquivo_env):
    """
    Explica por que USUARIO/SENHA não foram encontrados: arquivo ausente ou campos vazios.
    """
    nome_env = os.path.basename(arquivo_env)
    if not os.path.exists(arquivo_env):
        print(f"❌ Arquivo {nome_env} não encontrado na pasta do script. "
              f"Crie-o a partir do {nome_env}.exemplo.")
    else:
        print(f"❌ USUARIO e/ou SENHA não definidos no {nome_env}.")


# ======= LINHA DE COMANDO E MENU =======
def inteiro_positivo(valor):
    """
    Conversor do argparse: aceita só inteiros maiores que zero.
    """
    numero = int(valor)
    if numero <= 0:
        raise argparse.ArgumentTypeError("deve ser um número inteiro maior que zero")
    return numero


def lista_de_resolucoes(valor):
    """
    Conversor do argparse: transforma "1080p,720p" em ["1080p", "720p"].
    """
    resolucoes = [r.strip().lower() for r in valor.split(",") if r.strip()]
    invalidas = [r for r in resolucoes if not re.fullmatch(r"\d{3,4}p", r)]
    if not resolucoes or invalidas:
        raise argparse.ArgumentTypeError("use resoluções separadas por vírgula, ex.: 1080p,720p,480p")
    return resolucoes


def adicionar_argumentos_comuns(parser, *, ajuda_modo, url_aulas, arquivo_saida, pasta_destino,
                                resolucoes_prioridade, ajuda_headless):
    """
    Adiciona ao parser os argumentos que os dois scripts têm em comum: modo, --url, --csv, --pasta,
    --resolucoes, --limite-aulas, --limite-videos e --headless.
    """
    parser.add_argument("modo", nargs="?", choices=["duracao", "download", "1", "2"], help=ajuda_modo)
    parser.add_argument("--url", default=url_aulas,
                        help=f"URL da página de aulas do curso (padrão: {url_aulas})")
    parser.add_argument("--csv", default=arquivo_saida,
                        help=f"arquivo CSV de saída do modo duracao (padrão: {arquivo_saida})")
    parser.add_argument("--pasta", default=pasta_destino,
                        help=f"pasta de destino dos vídeos no modo download (padrão: {pasta_destino})")
    parser.add_argument("--resolucoes", type=lista_de_resolucoes, default=resolucoes_prioridade,
                        help=f"ordem de preferência das resoluções (padrão: {','.join(resolucoes_prioridade)})")
    parser.add_argument("--limite-aulas", type=inteiro_positivo, default=None,
                        help="processa só as N primeiras aulas (útil para testes)")
    parser.add_argument("--limite-videos", type=inteiro_positivo, default=None,
                        help="processa só os N primeiros vídeos de cada aula (útil para testes)")
    parser.add_argument("--headless", action="store_true", help=ajuda_headless)


def conferir_resolucoes_do_env(parser, args, resolucoes_prioridade, resolucoes_texto, arquivo_env):
    """
    O argparse só confere (type=lista_de_resolucoes) o que vem da linha de comando. Quando
    --resolucoes não é informado, a lista vem do arquivo de configuração e é conferida aqui,
    para um erro de digitação (ex.: "720" ou "1080p;720p") não passar despercebido e fazer o
    script baixar em uma resolução que você não escolheu. Encerra o script se estiver inválida.
    """
    if args.resolucoes is resolucoes_prioridade:
        try:
            lista_de_resolucoes(resolucoes_texto)
        except argparse.ArgumentTypeError as e:
            parser.exit(2, f"❌ RESOLUCOES inválido no {os.path.basename(arquivo_env)} "
                           f"(valor atual: {resolucoes_texto!r}): {e}\n")


def escolher_modo(modo_informado, texto_opcao_1, texto_opcao_2):
    """
    Retorna "duracao" ou "download". Se o modo não veio pela linha de comando, mostra o menu
    e pergunta. Retorna None se a opção digitada for inválida.
    """
    modos = {"1": "duracao", "2": "download"}
    modo = modos.get(modo_informado, modo_informado)
    if modo is not None:
        return modo

    print("🧠 Escolha o que deseja fazer:")
    print(f"1 - {texto_opcao_1}")
    print(f"2 - {texto_opcao_2}")
    modo = modos.get(input("Digite 1 ou 2: ").strip())
    if modo is None:
        print("❌ Opção inválida. Encerrando.")
    return modo


# ======= FORMATAÇÃO =======
def format_seconds_to_hhmmss(sec_float):
    """
    Formata um tempo em segundos para string hh:mm:ss ou mm:ss.
    """
    if sec_float is None:
        return None
    try:
        sec = int(round(float(sec_float)))
    except Exception:
        return None
    hours = sec // 3600
    minutes = (sec % 3600) // 60
    seconds = sec % 60
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def formatar_tamanho(num_bytes):
    """
    Formata um tamanho em bytes como "350.2 MB" ou "1.25 GB".
    """
    if num_bytes is None:
        return "?"
    mb = num_bytes / (1024 * 1024)
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    return f"{mb:.1f} MB"


# ======= ARQUIVOS =======
def limpar_nome(texto, limite=80):
    """
    Deixa um texto válido como nome de arquivo/pasta no Windows: remove caracteres inválidos e de
    controle (como quebras de linha), normaliza espaços, limita o tamanho (limite=0: sem limite)
    e remove ponto/espaço no final.
    """
    texto = re.sub(r"[\x00-\x1f\x7f]", " ", texto or "")
    texto = re.sub(r'[\\/*?:"<>|]', "", texto)
    texto = re.sub(r"\s+", " ", texto).strip()
    if limite and len(texto) > limite:
        texto = texto[:limite]
    return texto.rstrip(". ") or "sem nome"


def remover_se_existir(caminho):
    """
    Apaga o arquivo, se ele existir (sem erro se não existir ou não puder ser apagado).
    """
    try:
        if os.path.exists(caminho):
            os.remove(caminho)
    except OSError:
        pass


def salvar_em_csv(nome_arquivo, dados, header=None):
    """
    Salva a lista dos dados fornecidos em um arquivo CSV (separador ";").
    Se header for informado, ele é gravado como primeira linha (cabeçalho).
    Usa UTF-8 com BOM (utf-8-sig) para o Excel no Windows exibir os acentos corretamente.
    """
    with open(nome_arquivo, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, delimiter=";")
        if header:
            writer.writerow(header)
        for linha in dados:
            writer.writerow(linha)
    print(f"✅ Dados salvos no arquivo {nome_arquivo}")
