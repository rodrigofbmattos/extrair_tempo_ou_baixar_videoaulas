# extrair_tempo_ou_baixar_videoaulas
Scripts em Python que usam o **Selenium** para coletar a estrutura hierárquica de um curso online (aulas e suas videoaulas, com a duração de cada uma) e salvá-la em um arquivo CSV, ou para baixar as videoaulas seguindo essa estrutura.

O **Selenium** é uma das bibliotecas mais usadas em Python para automação de navegadores web (abrir páginas, clicar em botões, preencher formulários, etc).

Há um script para cada plataforma:

| Script | Plataforma | O que faz |
|---|---|---|
| `extrair_tempo_ou_baixar_videoaulas_estrategia.py` | Estratégia Concursos | Aulas → videoaulas, com duração (CSV) ou download em `.mp4` |
| `extrair_tempo_ou_baixar_videoaulas_tutory.py` | Plataforma Tutory | Módulos → aulas → videoaulas, com duração (CSV) ou download em pastas por módulo e aula |

O arquivo `comum_videoaulas.py` reúne o que os dois scripts têm em comum (configuração, linha de comando, menu, CSV e formatação) e precisa ficar na mesma pasta deles.

## Requisitos

- Python 3.9 ou superior
- Google Chrome instalado (o Selenium baixa o ChromeDriver compatível automaticamente)
- Só para a Tutory, opcional: **ffmpeg**, para salvar os vídeos em `.mp4`. Sem ele, os vídeos ficam em `.ts` (abrem normalmente no VLC). No Windows: `winget install ffmpeg` (depois, abra um terminal novo).

## Instalação

```bash
pip install -r requirements.txt
```

Isso instala o **Selenium**, o **requests** (downloads) e o **python-dotenv** (leitura dos arquivos `.env.estrategia` e `.env.tutory`).

## Configuração

Cada plataforma tem o seu arquivo de configuração, na mesma pasta dos scripts:

| Script | Arquivo | Modelo |
|---|---|---|
| `extrair_tempo_ou_baixar_videoaulas_estrategia.py` (Estratégia Concursos) | `.env.estrategia` | `.env.estrategia.exemplo` |
| `extrair_tempo_ou_baixar_videoaulas_tutory.py` (Plataforma Tutory) | `.env.tutory` | `.env.tutory.exemplo` |

Copie o modelo para o nome do arquivo (por exemplo, `.env.estrategia.exemplo` → `.env.estrategia`) e preencha o e-mail e a senha cadastrados na plataforma:

```
USUARIO=seu@email.com
SENHA=sua_senha
```

No mesmo arquivo também dá para definir, opcionalmente, `URL_AULAS`, `ARQUIVO_SAIDA`, `PASTA_DESTINO` e `RESOLUCOES` (veja os comentários no modelo). Como cada script lê só o seu arquivo, as configurações de uma plataforma nunca interferem na outra. Um valor inválido em `RESOLUCOES` faz o script parar com uma mensagem, em vez de baixar em uma resolução que você não escolheu.

## Uso

Sem argumentos, cada script pergunta o que fazer (1 = duração, 2 = download):

```bash
python extrair_tempo_ou_baixar_videoaulas_estrategia.py
python extrair_tempo_ou_baixar_videoaulas_tutory.py
```

Ou escolha o modo e as opções direto na linha de comando:

```bash
# Estratégia: salva a duração de todas as videoaulas em um CSV
python extrair_tempo_ou_baixar_videoaulas_estrategia.py duracao --url "URL_DA_PAGINA_DE_AULAS" --csv "Banco de Dados.csv"

# Estratégia: baixa as videoaulas (preferência 1080p, depois 720p)
python extrair_tempo_ou_baixar_videoaulas_estrategia.py download --pasta downloads --resolucoes 1080p,720p

# Tutory: baixa as videoaulas com 12 segmentos de cada vídeo ao mesmo tempo
python extrair_tempo_ou_baixar_videoaulas_tutory.py download --conexoes 12

# Teste rápido (vale para os dois): só as 2 primeiras aulas e os 3 primeiros vídeos de cada uma
python extrair_tempo_ou_baixar_videoaulas_tutory.py duracao --limite-aulas 2 --limite-videos 3
```

Opções dos dois scripts:

| Opção | Descrição |
|---|---|
| `duracao` / `download` | Modo de execução (também aceita `1` / `2`) |
| `--url` | URL da página de aulas do curso (no script do Estratégia, precisa ser do Estratégia) |
| `--csv` | Arquivo CSV gerado no modo `duracao` |
| `--pasta` | Pasta de destino dos vídeos no modo `download` |
| `--resolucoes` | Ordem de preferência das resoluções (padrão: `1080p,720p,480p,360p`) |
| `--limite-aulas N` | Processa só as N primeiras aulas |
| `--limite-videos N` | Processa só os N primeiros vídeos de cada aula |
| `--headless` | Executa o Chrome sem janela (um CAPTCHA ou verificação no login não poderá ser resolvido) |

Opções só da Tutory:

| Opção | Descrição |
|---|---|
| `--conexoes N` | Segmentos de cada vídeo baixados ao mesmo tempo, de 1 a 32 (padrão definido em `CONEXOES_PADRAO` no script). Use menos se o servidor começar a recusar |
| `--manter-ts` | Não converte para `.mp4`, mesmo com o ffmpeg instalado |

Use `--help` em qualquer um dos scripts para ver todas as opções e os valores padrão.

Se aparecer um CAPTCHA (Estratégia) ou uma verificação extra (Tutory) no login, resolva-a na janela do Chrome e aperte Enter no terminal, se o script pedir.

## Saída

**Estratégia Concursos**

- **Modo `duracao`:** CSV separado por `;` com as colunas Aula, Subtítulo, Vídeo, Videoaula e Duração (abre direto no Excel, com acentos).
- **Modo `download`:** um arquivo por vídeo, no formato `Aula - Subtítulo - Vídeo NN - Título (720p).mp4`.

**Plataforma Tutory**

- **Modo `duracao`:** CSV com as colunas Módulo, Aula, Vídeo, Videoaula e Duração, e a duração total do curso no terminal.
- **Modo `download`:** um arquivo por vídeo, em pastas por módulo e aula: `NN - Módulo/NN - Aula/NN - Videoaula (720p).mp4` (ou `.ts`, sem o ffmpeg). Os vídeos sem conversão são idênticos ao original; a conversão para `.mp4` não recodifica, portanto não perde qualidade.

**Nos dois:** vídeos já baixados por completo são pulados na próxima execução. Um download interrompido (erro, Ctrl+C ou janela fechada) não é confundido com um arquivo completo: o arquivo parcial é apagado e o vídeo é baixado de novo.
