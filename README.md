# Text-to-SQL com RAG — DeepSeek R1 + LangChain + ChromaDB

Pipeline inteligente de Text-to-SQL com Retrieval-Augmented Generation (RAG) de metadados, usando o modelo local **DeepSeek R1 32B** via Ollama.

---

## Estrutura do Projeto

```
IA/
├── config.py          # Configurações centralizadas (lê .env)
├── vector_store.py    # Ingestão de metadados: SQL → Embeddings → ChromaDB
├── sql_agent.py       # Pipeline RAG + LLM + Self-Correction + Read-Only guard
├── app.py             # Interface CLI interativa
├── requirements.txt   # Dependências Python
├── .env.example       # Template de variáveis de ambiente
└── chroma_db/         # Banco vetorial persistido (gerado na ingestão)
```

---

## Pré-requisitos

### 1. Ollama em execução com os modelos necessários

```bash
# Instalar o Ollama: https://ollama.com/download
ollama serve

# Baixar os modelos (em terminais separados ou sequencialmente)
ollama pull deepseek-r1:32b
ollama pull nomic-embed-text
```

### 2. Driver ODBC (para SQL Server)

- **Windows**: [Microsoft ODBC Driver 17+ for SQL Server](https://learn.microsoft.com/pt-br/sql/connect/odbc/download-odbc-driver-for-sql-server)
- **Linux**: `apt-get install msodbcsql17` (ou versão equivalente)

### 3. Configurar o `.env`

```bash
# Copie o template e preencha com suas credenciais
copy .env.example .env   # Windows
cp .env.example .env     # Linux/Mac
```

Edite o `.env` com as credenciais do seu banco de dados.

---

## Instalação

```bash
# Crie e ative um ambiente virtual (recomendado)
python -m venv .venv
.venv\Scripts\activate      # Windows
source .venv/bin/activate   # Linux/Mac

# Instale as dependências
pip install -r requirements.txt
```

---

## Uso

### Passo 1 — Ingestão de Metadados (obrigatório na primeira execução)

```bash
# Ingere os metadados do dicionário de dados no ChromaDB
python app.py --ingest

# Para re-ingestão completa (limpa o ChromaDB antes)
python app.py --ingest --reset
```

> **O que acontece:** Conecta ao banco, executa `SELECT dados, resumo, nomeTabela FROM dicionario_dados`, gera embeddings com `nomic-embed-text` e persiste no ChromaDB local.

### Passo 2 — Iniciar o Chat (modo interativo)

```bash
python app.py
```

```
╔══════════════════════════════════════════════════════════╗
║         🤖  Text-to-SQL com RAG  |  DeepSeek R1         ║
╚══════════════════════════════════════════════════════════╝

Você: Quais os 10 produtos mais vendidos no último trimestre?

⏳ Processando...

── SQL Gerado ──
  WITH vendas_trimestre AS (
      SELECT produto_id, SUM(quantidade) AS total_vendas
      FROM pedidos
      WHERE data_pedido >= DATEADD(QUARTER, -1, GETDATE())
      GROUP BY produto_id
  )
  SELECT TOP 10 p.nome, vt.total_vendas
  FROM vendas_trimestre vt
  JOIN produtos p ON p.id = vt.produto_id
  ORDER BY vt.total_vendas DESC

── Resultado (10 linha(s)) ──
┌──────────────────────────┬──────────────┐
│ nome                     │ total_vendas │
├──────────────────────────┼──────────────┤
│ Produto A                │ 1523         │
...
```

### Modo Single-Shot (uma pergunta por execução)

```bash
python app.py "Qual o total de clientes ativos por estado?"
```

### Flags disponíveis

| Flag           | Descrição                                              |
|----------------|--------------------------------------------------------|
| `--ingest`     | Executa ingestão antes de iniciar                      |
| `--reset`      | Limpa o ChromaDB (usar com `--ingest`)                 |
| `--no-color`   | Desativa cores ANSI                                    |
| `--verbose`    | Ativa logs detalhados de debug                         |

---

## Configuração do `.env`

| Variável              | Padrão                        | Descrição                              |
|-----------------------|-------------------------------|----------------------------------------|
| `DB_DRIVER`           | `mssql+pyodbc`                | Driver SQLAlchemy                      |
| `DB_HOST`             | `localhost`                   | Host do banco de dados                 |
| `DB_PORT`             | `1433`                        | Porta                                  |
| `DB_NAME`             | `meu_banco`                   | Nome do banco                          |
| `DB_USER`             | `sa`                          | Usuário                                |
| `DB_PASSWORD`         | —                             | Senha                                  |
| `DB_DRIVER_ODBC`      | `ODBC Driver 17 for SQL Server` | Driver ODBC (apenas mssql)            |
| `OLLAMA_BASE_URL`     | `http://localhost:11434`      | URL do servidor Ollama                 |
| `OLLAMA_LLM_MODEL`    | `deepseek-r1:32b`             | Modelo de geração de texto             |
| `OLLAMA_EMBED_MODEL`  | `nomic-embed-text`            | Modelo de embeddings                   |
| `CHROMA_PERSIST_DIR`  | `./chroma_db`                 | Diretório do banco vetorial            |
| `RETRIEVER_TOP_K`     | `5`                           | Tabelas relevantes recuperadas por RAG |
| `MAX_RETRY_ATTEMPTS`  | `3`                           | Tentativas de auto-correção do SQL     |
| `LLM_TEMPERATURE`     | `0.0`                         | Temperatura do LLM (0 = determinístico)|
| `LLM_NUM_PREDICT`     | `4096`                        | Máximo de tokens na resposta           |

---

## Arquitetura e Fluxo de Dados

```
Pergunta do usuário
       │
       ▼
[ChromaDB — Retrieval]
Busca vetorial por similaridade
Retorna os K metadados de tabelas mais relevantes
       │
       ▼
[Engenharia de Prompt]
System Prompt + Metadados RAG + Pergunta
       │
       ▼
[DeepSeek R1 32B via Ollama]
Raciocina em <think>...</think>
Gera SQL em ```sql ... ```
       │
       ▼
[Output Parser]
Remove <think>, extrai SQL puro
       │
       ▼
[Read-Only Guard]
Valida: bloqueia DROP/DELETE/UPDATE/INSERT
       │
       ▼
[SQLAlchemy — Execução]
Executa no banco de dados
       │
       ├── Sucesso → Exibe resultado formatado
       │
       └── Erro SQL → [Self-Correction Loop]
                      Envia erro ao DeepSeek R1
                      Gera SQL corrigido
                      (até 3 tentativas)
```

---

## Segurança

- **Read-Only dupla camada**: validação por regex (nível aplicação) + evento SQLAlchemy `before_execute`.
- **Comandos bloqueados**: `DROP`, `DELETE`, `UPDATE`, `INSERT`, `TRUNCATE`, `ALTER`, `CREATE`, `REPLACE`, `MERGE`, `EXEC`, `EXECUTE`, `GRANT`, `REVOKE`.
- **Credenciais isoladas**: lidas exclusivamente do `.env` (nunca hardcoded).

---

## Banco de Dados Compatíveis

| Banco         | `DB_DRIVER`            | Dependência adicional  |
|---------------|------------------------|------------------------|
| SQL Server    | `mssql+pyodbc`         | `pyodbc` + ODBC Driver |
| PostgreSQL    | `postgresql+psycopg2`  | `psycopg2-binary`      |
| MySQL/MariaDB | `mysql+pymysql`        | `pymysql`              |
| SQLite        | `sqlite`               | nativo                 |
