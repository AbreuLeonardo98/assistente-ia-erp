"""
sql_agent.py
------------
Núcleo do pipeline Text-to-SQL com RAG e Self-Correction.

Responsabilidades:
  1. Receber pergunta em linguagem natural.
  2. Fazer retrieval vetorial no ChromaDB para obter contexto de tabelas relevantes.
  3. Montar prompt enriquecido com metadados e enviar ao DeepSeek R1 32B.
  4. Pós-processar a resposta (remover <think>, extrair SQL puro).
  5. Executar a query em modo Read-Only com proteção contra DML/DDL destrutivo.
  6. Loop de auto-correção: até 3 tentativas em caso de erro de sintaxe SQL.
  7. Suporte a histórico de conversa por sessão (stateless — gerenciado pelo chamador).

Design de histórico:
  O SQLAgent é STATELESS em relação ao histórico. Ele recebe `history` como parâmetro
  e retorna o turno atual no resultado. Quem gerencia o histórico é o chamador
  (CLI ou API), garantindo isolamento total entre sessões simultâneas.
"""

import logging
import os
import re
from textwrap import dedent
from typing import List, Optional, Tuple, TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_ollama import ChatOllama
from langchain_google_genai import ChatGoogleGenerativeAI
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine

from config import get_settings
from vector_store import load_vector_store
from examples_store import load_examples_store

# ─── Logger ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s – %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("sql_agent")


# ═════════════════════════════════════════════════════════════════════════════
# 1. OUTPUT PARSER — Remove <think> e extrai SQL puro
# ═════════════════════════════════════════════════════════════════════════════

def parse_llm_response(raw_response: str) -> str:
    """
    Pós-processador robusto para respostas do DeepSeek R1.

    Etapas (em ordem):
      1. Remove todos os blocos <think>...</think> (incluindo multi-linha).
      2. Tenta extrair SQL de blocos Markdown (```sql ... ``` ou ``` ... ```).
      3. Fallback: remove linhas em branco redundantes e retorna o texto limpo.

    Returns:
        String contendo exclusivamente a query SQL executável.
    """
    # Etapa 1: Remove blocos <think>...</think> (DOTALL = multi-linha)
    cleaned = re.sub(r"<think>.*?</think>", "", raw_response, flags=re.DOTALL | re.IGNORECASE)

    # Etapa 2: Extrai bloco ```sql ... ``` (prioritário)
    sql_block_match = re.search(
        r"```sql\s*(.*?)\s*```",
        cleaned,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if sql_block_match:
        return sql_block_match.group(1).strip()

    # Etapa 2b: Extrai bloco genérico ``` ... ``` (fallback de Markdown)
    generic_block_match = re.search(
        r"```\s*(.*?)\s*```",
        cleaned,
        flags=re.DOTALL,
    )
    if generic_block_match:
        candidate = generic_block_match.group(1).strip()
        # Verifica se o conteúdo parece ser SQL
        if re.search(r"\b(SELECT|WITH|INSERT|UPDATE|DELETE|CREATE)\b", candidate, re.IGNORECASE):
            return candidate

    # Etapa 3: Fallback — retorna o texto limpo sem espaços/quebras excessivos
    fallback = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return fallback


def remove_think_tags(text: str) -> str:
    """Remove blocos <think> da resposta do LLM para exibição limpa de texto."""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE).strip()


# ═════════════════════════════════════════════════════════════════════════════
# 2. PROTEÇÃO READ-ONLY — Bloqueia DML/DDL destrutivo
# ═════════════════════════════════════════════════════════════════════════════

# Padrão de comandos SQL proibidos (segurança da camada de aplicação)
_FORBIDDEN_SQL_PATTERN = re.compile(
    r"^\s*(DROP|DELETE|UPDATE|INSERT|TRUNCATE|ALTER|CREATE|REPLACE|MERGE|EXEC|EXECUTE|GRANT|REVOKE)\b",
    flags=re.IGNORECASE | re.MULTILINE,
)


def _validate_read_only(sql: str) -> None:
    """
    Verifica se a query contém comandos destrutivos.
    Lança ValueError com mensagem descritiva se detectar violação.
    """
    match = _FORBIDDEN_SQL_PATTERN.search(sql)
    if match:
        command = match.group(1).upper()
        raise ValueError(
            f"[SEGURANÇA] Comando '{command}' detectado na query gerada. "
            "Apenas operações SELECT/WITH são permitidas nesta conexão."
        )


def _create_readonly_engine(settings) -> Engine:
    """
    Cria um engine SQLAlchemy com proteção dupla de read-only:
      - Nível de aplicação: validação via regex antes da execução.
      - Nível de evento SQLAlchemy: intercepta qualquer statement antes de enviar ao banco.
    """
    engine = create_engine(
        settings.get_database_url(),
        echo=False,
        # Pool pequeno pois é uso conversacional
        pool_size=2,
        max_overflow=0,
    )

    @event.listens_for(engine, "before_execute")
    def _before_execute(conn, clauseelement, multiparams, params, execution_options):
        """Intercepta toda execução SQL no nível do engine."""
        # Obtém o texto raw do statement
        raw_sql = str(clauseelement)
        _validate_read_only(raw_sql)

    return engine


# ═════════════════════════════════════════════════════════════════════════════
# 3. ENGENHARIA DE PROMPT
# ═════════════════════════════════════════════════════════════════════════════

SYSTEM_PROMPT = dedent("""
    Você é um especialista em SQL e análise de dados. Seu trabalho é converter
    perguntas em linguagem natural em queries SQL precisas e eficientes.

    ## Regras Obrigatórias — LEIA COM ATENÇÃO

    1. **USE EXCLUSIVAMENTE as tabelas listadas no catálogo e nos metadados fornecidos.**
       - O prompt do usuário sempre conterá a seção "Catálogo Completo de Tabelas".
       - O prompt do usuário sempre conterá a seção "Metadados das Tabelas Relevantes".
       - Você JAMAIS deve usar um nome de tabela que não apareça nessas seções.
       - Se inventar um nome de tabela, a query será rejeitada antes de chegar ao banco.

    2. **USE EXCLUSIVAMENTE as colunas listadas no DDL (CREATE TABLE).**
       - Você JAMAIS deve adivinhar ou inventar nomes de colunas (ex: não invente 'InvNetAmount' se não estiver no DDL).
       - Leia o DDL fornecido em "Metadados Detalhados das Tabelas Relevantes" linha por linha para saber exatamente quais colunas existem.
       - Se a pergunta pedir um dado e a coluna não estiver no DDL, não invente.

    3. **Se não houver tabelas/colunas suficientes para responder, recuse explicitamente.**
       Caso os metadados fornecidos não contenham as tabelas/colunas necessárias para
       responder à pergunta, responda APENAS com:
       ```sql
       -- IMPOSSÍVEL: as tabelas/colunas necessárias não estão disponíveis no dicionário de dados.
       -- Tabelas disponíveis no contexto: [liste aqui os nomes que você recebeu]
       -- Reformule a pergunta ou solicite a inclusão das colunas no dicionário.
       ```

    4. **Raciocínio detalhado dentro de <think>**:
       Antes de escrever o SQL, analise dentro das tags <think>:
         - Verifique CADA tabela que pretende usar contra o catálogo fornecido.
         - Liste EXATAMENTE os nomes das colunas que você encontrou no DDL para usar na query. Se não achar no DDL, aborte a tentativa.
         - Quais colunas usar para JOINs.
         - A sintaxe correta para o banco de dados (T-SQL / SQL Server).

    5. **SQL final exclusivamente em bloco Markdown**:
       Coloque o código SQL final APENAS dentro de:
       ```sql
       -- sua query aqui
       ```
       Não inclua nenhuma explicação fora das tags <think>.

    5. **Queries seguras e read-only**:
       Gere APENAS queries SELECT ou WITH (CTEs). Nunca gere DROP, DELETE,
       UPDATE, INSERT, CREATE, TRUNCATE ou qualquer comando destrutivo.

    6. **Qualidade do SQL**:
       - Use aliases descritivos para tabelas e colunas.
       - Prefira CTEs (WITH) para queries complexas.
       - Adicione comentários inline quando a lógica não for trivial.
""").strip()


# ── Tipo para um turno de conversa ───────────────────────────────────────────
class ConversationTurn(TypedDict):
    """
    Representa um par pergunta/SQL de uma conversa.
    Usado para montar o histórico injetado no prompt.

    Campos:
      question : Pergunta original do usuário.
      sql      : SQL gerado e executado com sucesso (ou None se houve erro).
      error    : Mensagem de erro, se a consulta falhou (ou None).
      answer   : Resposta em linguagem natural gerada (ou None).
    """
    question: str
    sql: Optional[str]
    error: Optional[str]
    answer: Optional[str]


def _format_history_section(history: List[ConversationTurn]) -> str:
    """
    Formata o histórico de turnos anteriores como texto para o prompt.
    Inclui apenas os turnos bem-sucedidos (com SQL gerado) para não
    poluir o contexto com erros anteriores.
    """
    if not history:
        return ""

    lines = ["## Histórico da Conversa (turnos anteriores)\n"]
    for i, turn in enumerate(history, start=1):
        lines.append(f"### Turno {i}")
        lines.append(f"**Pergunta:** {turn['question']}")
        if turn.get("sql"):
            lines.append(f"**SQL gerado:**")
            lines.append(f"```sql\n{turn['sql']}\n```")
        if turn.get("error"):
            lines.append(f"**Resultado:** Falhou com erro — `{turn['error']}`")
        lines.append("")

    return "\n".join(lines)


def _build_user_prompt(
    question: str,
    context: str,
    all_tables: List[str],
    regras_negocio: Optional[str] = None,
    extra_regras: Optional[str] = None,
    examples: Optional[List[dict]] = None,
    history: Optional[List[ConversationTurn]] = None,
    error_feedback: Optional[str] = None,
) -> str:
    """
    Monta o prompt do usuário com:
      - Catálogo completo de tabelas disponíveis (âncora anti-alucinação).
      - Exemplos few-shot dinâmicos similares à pergunta (se disponíveis).
      - Histórico dos turnos anteriores da sessão (se houver).
      - Metadados detalhados das tabelas mais relevantes (via RAG).
      - Pergunta atual do usuário.
      - Feedback de erro para self-correction (se houver).
    """
    parts = []

    # ── Catálogo completo (âncora anti-alucinação) ────────────────────────────
    # Lista TODOS os nomes de tabela conhecidos — o modelo não pode usar outros.
    catalog_lines = "\n".join(f"  - {t}" for t in sorted(all_tables))
    parts.append(dedent(f"""
        ## ⚠️ Catálogo Completo de Tabelas Disponíveis

        Estas são as ÚNICAS tabelas que existem no banco de dados.
        Você NÃO pode usar nenhuma tabela que não esteja nesta lista.
        Se inventar um nome de tabela, a query será bloqueada.

        Tabelas disponíveis ({len(all_tables)} no total):
{catalog_lines}
    """).strip())

    # ── Regras de Negócio Globais ─────────────────────────────────────────────
    regras_combinadas = ""
    if regras_negocio:
        regras_combinadas += regras_negocio + "\n\n"
    if extra_regras:
        regras_combinadas += extra_regras + "\n\n"

    if regras_combinadas.strip():
        parts.append(dedent(f"""
            ## 📜 Regras de Negócio Globais da Empresa

            Siga estas regras OBRIGATORIAMENTE para gerar as queries:

            {regras_combinadas.strip()}
        """).strip())

    # ── Exemplos Few-Shot Dinâmicos ──────────────────────────────────────────────
    if examples:
        ex_lines = ["## Exemplos de Perguntas Já Respondidas Corretamente\n"]
        ex_lines.append(
            "> Use estes exemplos como referência de estilo e padrão SQL para este banco.\n"
        )
        for i, ex in enumerate(examples, start=1):
            ex_lines.append(f"### Exemplo {i}")
            ex_lines.append(f"**Pergunta:** {ex['question']}")
            ex_lines.append("**SQL correto:**")
            ex_lines.append(f"```sql\n{ex['sql']}\n```")
            ex_lines.append("")
        parts.append("\n".join(ex_lines))

    # ── Histórico da sessão ───────────────────────────────────────────────────
    if history:
        history_section = _format_history_section(history)
        if history_section:
            parts.append(history_section)
            parts.append(
                "> **Atenção:** Use o histórico acima apenas para entender "
                "referências contextuais (ex: 'desses', 'os mesmos', 'filtre por'). "
                "O esquema de tabelas correto está no catálogo e nos metadados abaixo."
            )

    # ── Metadados RAG (DDL detalhado das tabelas mais relevantes) ────────────
    parts.append(dedent(f"""
        ## Metadados Detalhados das Tabelas Relevantes (via RAG)

        Os seguintes DDLs e resumos foram recuperados para as tabelas mais
        relevantes à sua pergunta. Use-os para conhecer colunas e tipos exatos.

        ---
        {context}
        ---

        ## Pergunta Atual do Usuário

        {question}
    """).strip())

    # ── Feedback de erro (self-correction) ────────────────────────────────────
    if error_feedback:
        parts.append(dedent(f"""

            ## ⚠️ Correção Necessária

            A query SQL que você gerou anteriormente produziu o seguinte erro ao ser executada:

            ```
            {error_feedback}
            ```

            Analise o erro dentro das tags <think>, identifique o problema
            e gere uma nova query SQL corrigida usando APENAS as tabelas do catálogo acima.
        """).strip())

    return "\n\n".join(parts)


# ═════════════════════════════════════════════════════════════════════════════
# 4. SQL AGENT — Classe principal
# ═════════════════════════════════════════════════════════════════════════════

class SQLAgent:
    """
    Agente Text-to-SQL com RAG e self-correction.

    Fluxo de execução do método `run`:
      1. Retrieval vetorial → contexto de metadados relevantes.
      2. Prompt montado com contexto + pergunta → LLM (DeepSeek R1).
      3. Output parser → SQL puro extraído da resposta.
      4. Validação de segurança (read-only guard).
      5. Execução no banco de dados.
      6. Em caso de erro SQL → retry loop (até MAX_RETRY_ATTEMPTS).
    """

    def __init__(self):
        self.settings = get_settings()
        self._llm = self._init_llm()
        self._vector_store, self._embed_model = self._init_vector_store()
        self._engine = _create_readonly_engine(self.settings)
        # Cache do catálogo de tabelas (carregado uma vez na inicialização)
        self._all_known_tables: List[str] = self._load_all_known_tables()
        # Regras de Negócio Globais
        self._regras_negocio: str = self._load_regras_negocio()
        # Retriever de exemplos few-shot (opcional — não falha se vazio)
        self._examples_retriever = self._init_examples_retriever()
        logger.info(
            f"✓ SQLAgent inicializado com sucesso. "
            f"{len(self._all_known_tables)} tabela(s) no catálogo."
        )

    def _init_llm(self):
        """Inicializa o LLM (DeepSeek R1 via Ollama ou Gemini via Google)."""
        if self.settings.LLM_PROVIDER.lower() == "gemini":
            logger.info("Conectando ao Google Gemini: model='gemini-2.5-flash'")
            if not self.settings.GOOGLE_API_KEY:
                raise ValueError("GOOGLE_API_KEY não encontrada no .env para o provedor gemini.")
            return ChatGoogleGenerativeAI(
                model="gemini-2.5-flash",
                temperature=self.settings.LLM_TEMPERATURE,
                max_output_tokens=self.settings.LLM_NUM_PREDICT,
                google_api_key=self.settings.GOOGLE_API_KEY,
            )
        else:
            logger.info(
                f"Conectando ao Ollama: model='{self.settings.OLLAMA_LLM_MODEL}', "
                f"base_url='{self.settings.OLLAMA_BASE_URL}'"
            )
            return ChatOllama(
                model=self.settings.OLLAMA_LLM_MODEL,
                base_url=self.settings.OLLAMA_BASE_URL,
                temperature=self.settings.LLM_TEMPERATURE,
                num_predict=self.settings.LLM_NUM_PREDICT,
            )

    def _init_vector_store(self):
        """Carrega o ChromaDB de metadados persistido em disco."""
        return load_vector_store()

    def _init_examples_retriever(self):
        """
        Carrega a coleção de exemplos few-shot do ChromaDB.
        Retorna None silenciosamente se a coleção não estiver disponível.
        """
        try:
            self._examples_store, self._examples_embed_model = load_examples_store()
            if self._examples_store is None:
                return None
            
            count = self._examples_store.count()
            if count == 0:
                logger.warning(
                    "Coleção de exemplos vazia. "
                    "Execute: python examples_store.py"
                )
                self._examples_store = None
                self._examples_embed_model = None
                return None
            logger.info(f"✓ {count} exemplo(s) few-shot carregado(s).")
            return self._examples_store
        except Exception as exc:
            logger.warning(f"Não foi possível carregar exemplos few-shot: {exc}")
            self._examples_store = None
            self._examples_embed_model = None
            return None

    def _load_all_known_tables(self) -> List[str]:
        """
        Carrega o catálogo completo de tabelas disponíveis diretamente do ChromaDB.
        Usa os IDs dos documentos (que são os nomeTabela) para montar a lista.
        Este catálogo é injetado em TODOS os prompts como âncora anti-alucinação.
        """
        try:
            result = self._vector_store.get(include=[])  # apenas IDs, sem embeddings
            table_names = result.get("ids", [])
            logger.info(f"✓ Catálogo de tabelas carregado: {len(table_names)} tabela(s).")
            return table_names
        except Exception as exc:
            logger.warning(f"Não foi possível carregar o catálogo de tabelas: {exc}")
            return []

    def _load_regras_negocio(self) -> str:
        """Lê o arquivo de regras de negócio globais da raiz do projeto."""
        path = "regras_negocio.md"
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    regras = f.read().strip()
                logger.info(f"✓ Regras de negócio carregadas ({len(regras)} bytes).")
                return regras
            except Exception as exc:
                logger.warning(f"Erro ao ler {path}: {exc}")
        return ""

    def _validate_table_names(self, sql: str) -> Optional[str]:
        """
        Extrai todos os nomes de tabela usados no SQL gerado e verifica
        se cada um existe no catálogo de tabelas conhecidas.

        Retorna:
          - None          → todas as tabelas são válidas
          - str (erro)    → mensagem de erro com as tabelas inventadas,
                            pronta para ser injetada no self-correction loop
        """
        if not self._all_known_tables:
            # Catálogo vazio (ChromaDB não populado) — não bloqueia
            return None

        # Extrai nomes após FROM, JOIN e CTEs (WITH alias AS ...)
        # Captura: FROM tabela, JOIN tabela, FROM esquema.tabela
        table_pattern = re.compile(
            r"(?:FROM|JOIN)\s+([\w\.]+)"
            r"|WITH\s+\w+\s+AS\s*\(",  # CTEs: não captura nome falso
            flags=re.IGNORECASE,
        )

        used_tables = set()
        for match in table_pattern.finditer(sql):
            if match.group(1):  # grupo 1 = nome após FROM/JOIN
                # Remove schema prefix se houver (ex: dbo.MinhaTabela → MinhaTabela)
                name = match.group(1).split(".")[-1].strip()
                # Ignora CTEs: um nome só é CTE se aparecer no WITH ... AS
                used_tables.add(name)

        # Nomes dos CTEs definidos na própria query (não são tabelas reais)
        cte_pattern = re.compile(
            r"WITH\s+(\w+)\s+AS\s*\(",
            flags=re.IGNORECASE,
        )
        # Coleta todos os CTEs declarados
        cte_names = set()
        cte_full_pattern = re.compile(r"(?:WITH|,)\s*(\w+)\s+AS\s*\(", re.IGNORECASE)
        for m in cte_full_pattern.finditer(sql):
            cte_names.add(m.group(1).upper())

        # Catálogo em uppercase para comparação case-insensitive
        known_upper = {t.upper() for t in self._all_known_tables}

        invented = [
            name for name in used_tables
            if name.upper() not in known_upper
            and name.upper() not in cte_names
        ]

        if invented:
            tabelas_str = ", ".join(f"'{t}'" for t in invented)
            known_str   = ", ".join(sorted(self._all_known_tables))
            error_msg = (
                f"[TABELAS INVÁLIDAS] A query usa tabela(s) que NÃO existem "
                f"no dicionário de dados: {tabelas_str}.\n"
                f"Você deve usar APENAS tabelas do catálogo disponível.\n"
                f"Tabelas válidas: {known_str}"
            )
            logger.warning(
                f"Tabelas inventadas detectadas: {invented}. "
                "Acionando self-correction..."
            )
            return error_msg

        return None

    # ── Retrieval ─────────────────────────────────────────────────────────────

    def _retrieve_context(self, question: str) -> str:
        """
        Busca no ChromaDB os documentos de metadados mais relevantes usando a API nativa.
        Retorna o conteúdo concatenado como string de contexto.
        """
        try:
            question_embedding = self._embed_model.embed_query(question)
            results = self._vector_store.query(
                query_embeddings=[question_embedding],
                n_results=self.settings.RETRIEVER_TOP_K
            )
            
            docs = results.get("documents", [[]])[0]
            if not docs:
                logger.warning("Nenhum documento relevante encontrado no ChromaDB.")
                return "Nenhum metadado relevante encontrado."

            context_parts = []
            for i, doc in enumerate(docs, start=1):
                context_parts.append(f"### Tabela {i}\n{doc}")

            context = "\n\n".join(context_parts)
            logger.info(f"✓ {len(docs)} documento(s) de metadados recuperado(s).")
            return context
        except Exception as exc:
            logger.warning(f"Falha ao recuperar metadados: {exc}")
            return "Nenhum metadado relevante encontrado devido a erro."

    def _retrieve_examples(self, question: str) -> List[dict]:
        """
        Busca os exemplos few-shot mais similares à pergunta atual.
        Usa busca direta na coleção ChromaDB nativa.
        Retorna lista vazia em qualquer falha (não bloqueia o pipeline).
        """
        if getattr(self, '_examples_store', None) is None:
            return []
        try:
            question_embedding = self._examples_embed_model.embed_query(question)
            
            count = self._examples_store.count()
            k = min(self.settings.EXAMPLES_TOP_K, count)
            if k == 0: return []
            
            results = self._examples_store.query(
                query_embeddings=[question_embedding],
                n_results=k
            )
            
            docs = results.get("documents", [[]])[0]
            metadatas = results.get("metadatas", [[]])[0]
            
            examples = []
            for doc, meta in zip(docs, metadatas):
                sql = meta.get("sql", "").strip() if meta else ""
                if sql:
                    examples.append({
                        "question": doc,
                        "sql": sql,
                    })
                    
            if examples:
                logger.info(f"✓ {len(examples)} exemplo(s) few-shot recuperado(s).")
            return examples
        except Exception as exc:
            logger.warning(
                f"Erro ao recuperar exemplos few-shot: {exc}\n"
                "Few-shot desativado para esta sessão."
            )
            self._examples_store = None
            return []

    # ── Intent & Análise de Dados ─────────────────────────────────────────────

    def _evaluate_intent(self, question: str) -> Tuple[bool, Optional[str]]:
        """
        Avalia se a intenção do usuário é apenas uma conversa (saudação, etc) ou
        se exige consulta de banco de dados.
        Retorna (is_database_query, conversation_response).
        """
        prompt = f"""
Você é um assistente prestativo. Analise a seguinte entrada do usuário:
"{question}"

Se for uma saudação (ex: "oi", "bom dia", "olá") ou uma conversa geral que NÃO necessita
consultar um banco de dados corporativo para ser respondida, responda na primeira linha a palavra "CONVERSATION"
e na segunda linha a sua resposta amigável para o usuário.

Se for uma pergunta que exige dados, métricas ou informações de negócios (mesmo que implícito no contexto),
responda APENAS "DATABASE" na primeira linha.
"""
        messages = [HumanMessage(content=prompt.strip())]
        response = self._llm.invoke(messages)
        text = remove_think_tags(str(response.content)).strip()
        
        if text.upper().startswith("CONVERSATION"):
            parts = text.split("\n", 1)
            answer = parts[1].strip() if len(parts) > 1 else "Olá! Como posso ajudar você hoje?"
            return False, answer
            
        return True, None

    def _generate_data_analysis(self, question: str, sql: str, columns: list, rows: list) -> str:
        """
        Gera uma resposta em linguagem natural explicando os resultados da query.
        """
        prompt = f"""
Você é um analista de dados. O usuário fez a seguinte pergunta:
"{question}"

Para responder, o sistema executou a seguinte query SQL:
```sql
{sql}
```

E obteve os seguintes resultados ({len(rows)} linhas):
Colunas: {columns}
Dados:
{rows}

Por favor, forneça uma resposta clara e amigável em linguagem natural que responda DIRETAMENTE à pergunta do usuário usando os dados acima.
Se os dados estiverem vazios, informe que não foram encontrados resultados para os critérios especificados.
Não explique a query SQL, foque apenas em fornecer a resposta para o usuário final.
"""
        messages = [HumanMessage(content=prompt.strip())]
        response = self._llm.invoke(messages)
        return remove_think_tags(str(response.content)).strip()

    # ── LLM Call ──────────────────────────────────────────────────────────────

    def _call_llm(
        self,
        question: str,
        context: str,
        examples: Optional[List[dict]] = None,
        history: Optional[List[ConversationTurn]] = None,
        error_feedback: Optional[str] = None,
        extra_regras: Optional[str] = None,
    ) -> str:
        """
        Monta as mensagens e chama o DeepSeek R1.
        Injeta catálogo completo, exemplos few-shot, histórico e contexto RAG.
        Retorna a resposta bruta (ainda com tags <think> e Markdown).
        """
        messages = [
            SystemMessage(content=SYSTEM_PROMPT),
            HumanMessage(
                content=_build_user_prompt(
                    question,
                    context,
                    all_tables=self._all_known_tables,
                    regras_negocio=self._regras_negocio,
                    extra_regras=extra_regras,
                    examples=examples,
                    history=history,
                    error_feedback=error_feedback,
                )
            ),
        ]
        logger.info("Chamando o LLM... (pode levar alguns segundos)")
        response = self._llm.invoke(messages)
        content = response.content
        
        if isinstance(content, list):
            text_parts = []
            for part in content:
                if isinstance(part, str):
                    text_parts.append(part)
                elif isinstance(part, dict) and "text" in part:
                    text_parts.append(part["text"])
            return "".join(text_parts)
            
        return str(content) if content is not None else ""

    # ── Execução SQL ──────────────────────────────────────────────────────────

    def _execute_sql(self, sql: str) -> Tuple[list, list]:
        """
        Executa a query SQL no banco de dados.
        Retorna (colunas, linhas) para exibição.
        Lança exceções em caso de erro de sintaxe ou segurança.
        """
        # Validação de segurança na camada de aplicação (dupla proteção)
        _validate_read_only(sql)

        with self._engine.connect() as conn:
            result = conn.execute(text(sql))
            columns = list(result.keys())
            rows = result.fetchall()

        return columns, rows

    # ── Pipeline principal ────────────────────────────────────────────────────

    def run(
        self,
        question: str,
        history: Optional[List[ConversationTurn]] = None,
        extra_regras: Optional[str] = None,
    ) -> dict:
        """
        Executa o pipeline completo Text-to-SQL com RAG, self-correction e histórico.

        O agente é STATELESS: não armazena histórico internamente.
        O chamador (CLI ou API) é responsável por manter e passar o histórico
        de cada sessão, garantindo isolamento entre usuários simultâneos.

        Args:
            question : Pergunta em linguagem natural do usuário.
            history  : Lista de turnos anteriores da sessão (opcional).
                       Cada turno é um ConversationTurn com 'question', 'sql', 'error'.
            extra_regras : Regras adicionais injetadas dinamicamente (opcional).

        Returns:
            Dicionário com:
              - 'sql'          : SQL gerado e executado com sucesso.
              - 'columns'      : Lista de nomes de colunas do resultado.
              - 'rows'         : Lista de tuplas com os dados retornados.
              - 'attempts'     : Número de tentativas realizadas.
              - 'error'        : Mensagem de erro (se todas as tentativas falharem).
              - 'current_turn' : ConversationTurn deste turno, pronto para ser
                                 appendado ao histórico pelo chamador.
        """
        history = history or []
        logger.info(
            f"\n{'='*60}\n"
            f"Nova pergunta: {question}\n"
            f"Histórico da sessão: {len(history)} turno(s) anteriores\n"
            f"{'='*60}"
        )

        # 0. Avaliação de Intenção (Routing)
        is_database_query, conversation_response = self._evaluate_intent(question)
        if not is_database_query:
            logger.info("Intenção de Conversa detectada. Pulando o pipeline SQL.")
            current_turn: ConversationTurn = {
                "question": question,
                "sql": None,
                "error": None,
                "answer": conversation_response,
            }
            return {
                "sql": None,
                "columns": [],
                "rows": [],
                "attempts": 0,
                "error": None,
                "current_turn": current_turn,
                "answer": conversation_response,
            }

        # 1. Retrieval vetorial de metadados
        context = self._retrieve_context(question)

        # 2. Retrieval de exemplos few-shot similares
        examples = self._retrieve_examples(question)

        # 2. Self-correction loop
        error_feedback: Optional[str] = None
        last_sql: Optional[str] = None
        last_error: Optional[str] = None

        for attempt in range(1, self.settings.MAX_RETRY_ATTEMPTS + 1):
            logger.info(f"Tentativa {attempt}/{self.settings.MAX_RETRY_ATTEMPTS}...")

            # 3. Chamar o LLM (histórico + contexto RAG + exemplos few-shot + regras dinâmicas)
            raw_response = self._call_llm(question, context, examples, history, error_feedback, extra_regras)
            logger.debug(f"Resposta bruta do LLM:\n{raw_response}")

            # 4. Pós-processamento: extrai SQL puro
            sql = parse_llm_response(raw_response)
            last_sql = sql

            logger.info(f"SQL gerado:\n{sql}\n")

            if not sql:
                error_feedback = "A resposta do modelo não continha nenhum código SQL válido."
                last_error = error_feedback
                logger.warning(error_feedback)
                continue

            # 5. Validar nomes de tabela (anti-alucinação) antes de ir ao banco
            table_error = self._validate_table_names(sql)
            if table_error:
                error_feedback = table_error
                last_error = table_error
                continue  # dispara nova tentativa com mensagem de correção

            # 6. Executar a query
            try:
                columns, rows = self._execute_sql(sql)
                logger.info(
                    f"✓ Query executada com sucesso na tentativa {attempt}. "
                    f"{len(rows)} linha(s) retornada(s)."
                )
                
                # 7. Análise de Dados (Gerar resposta em linguagem natural)
                logger.info("Gerando análise de dados em linguagem natural...")
                answer = self._generate_data_analysis(question, sql, columns, rows)
                
                current_turn: ConversationTurn = {
                    "question": question,
                    "sql": sql,
                    "error": None,
                    "answer": answer,
                }
                return {
                    "sql": sql,
                    "columns": columns,
                    "rows": rows,
                    "attempts": attempt,
                    "error": None,
                    "current_turn": current_turn,
                    "answer": answer,
                }

            except ValueError as sec_err:
                # Erro de segurança — não faz sentido tentar novamente
                logger.error(f"[SEGURANÇA] {sec_err}")
                current_turn = {
                    "question": question,
                    "sql": sql,
                    "error": str(sec_err),
                    "answer": None,
                }
                return {
                    "sql": sql,
                    "columns": [],
                    "rows": [],
                    "attempts": attempt,
                    "error": str(sec_err),
                    "current_turn": current_turn,
                    "answer": None,
                }

            except Exception as sql_err:
                # Erro de sintaxe ou execução SQL → alimenta o loop de correção
                error_msg = str(sql_err)
                logger.warning(
                    f"Erro SQL na tentativa {attempt}: {error_msg}\n"
                    "Enviando feedback para o LLM corrigir..."
                )
                error_feedback = error_msg
                last_error = error_msg

        # Todas as tentativas falharam
        logger.error(
            f"Todas as {self.settings.MAX_RETRY_ATTEMPTS} tentativas falharam. "
            f"Último erro: {last_error}"
        )
        current_turn = {
            "question": question,
            "sql": last_sql,
            "error": last_error,
            "answer": None,
        }
        return {
            "sql": last_sql,
            "columns": [],
            "rows": [],
            "attempts": self.settings.MAX_RETRY_ATTEMPTS,
            "error": last_error,
            "current_turn": current_turn,
            "answer": None,
        }
