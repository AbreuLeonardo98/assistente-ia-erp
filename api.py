"""
api.py
------
API REST com FastAPI para o sistema Text-to-SQL com RAG.

Endpoints:
  POST   /session            → Cria uma nova sessão de conversa
  POST   /query              → Envia uma pergunta (mantém histórico por sessão)
  GET    /session/{id}       → Retorna o histórico de uma sessão
  DELETE /session/{id}       → Encerra e limpa uma sessão
  GET    /health             → Health check do serviço

Design de sessão:
  - Sem login. O cliente recebe um session_id (UUID) e o usa em todo request.
  - Histórico mantido em memória (por processo). Reiniciar o servidor limpa tudo.
  - Sessões expiram automaticamente após SESSION_TTL_MINUTES de inatividade.

Uso:
  uvicorn api:app --host 0.0.0.0 --port 8000 --reload
"""

import json
import logging
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import Dict, List, Optional

from fastapi import FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from config import get_settings
from sql_agent import ConversationTurn, SQLAgent

# ─── Logger ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s – %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("api")

# ─── Configurações ────────────────────────────────────────────────────────────
settings = get_settings()

from session_db import SessionData, SessionStore, SESSION_TTL_MINUTES
# ─── Instâncias globais ───────────────────────────────────────────────────────
store = SessionStore()
agent: Optional[SQLAgent] = None


# ═════════════════════════════════════════════════════════════════════════════
# MODELOS PYDANTIC (Request / Response)
# ═════════════════════════════════════════════════════════════════════════════

class QueryRequest(BaseModel):
    session_id: str = Field(
        ...,
        description="ID da sessão obtido em POST /session.",
        example="f3a2c1d0-1234-5678-abcd-ef0123456789",
    )
    question: str = Field(
        ...,
        min_length=3,
        description="Pergunta em linguagem natural.",
        example="Quais os 10 produtos mais vendidos no último mês?",
    )


class QueryResponse(BaseModel):
    session_id: str
    question: str
    sql: Optional[str]
    columns: List[str]
    rows: List[List]          # lista de listas (serializável em JSON)
    row_count: int
    attempts: int
    error: Optional[str]
    turn_number: int          # número do turno na sessão
    answer: Optional[str] = None


class SessionCreatedResponse(BaseModel):
    session_id: str
    message: str
    expires_in_minutes: int


class SessionHistoryTurn(BaseModel):
    turn: int
    question: str
    sql: Optional[str]
    error: Optional[str]
    answer: Optional[str] = None


class SessionHistoryResponse(BaseModel):
    session_id: str
    turn_count: int
    created_at: str
    last_activity: str
    expires_at: str
    history: List[SessionHistoryTurn]


class SessionDeletedResponse(BaseModel):
    session_id: str
    message: str


class HealthResponse(BaseModel):
    status: str
    active_sessions: int
    model: str
    embed_model: str
    chroma_dir: str


# ═════════════════════════════════════════════════════════════════════════════
# LIFESPAN — inicialização e encerramento da aplicação
# ═════════════════════════════════════════════════════════════════════════════

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Inicializa o SQLAgent na subida da API."""
    global agent
    logger.info("Inicializando SQLAgent...")
    try:
        agent = SQLAgent()
        logger.info("✓ SQLAgent pronto.")
    except Exception as exc:
        logger.error(f"Falha ao inicializar SQLAgent: {exc}")
        raise RuntimeError(
            "Não foi possível inicializar o SQLAgent. "
            "Verifique se o Ollama está em execução e o ChromaDB foi populado."
        ) from exc
    yield
    logger.info("API encerrada.")


# ═════════════════════════════════════════════════════════════════════════════
# APLICAÇÃO FASTAPI
# ═════════════════════════════════════════════════════════════════════════════

app = FastAPI(
    title="Text-to-SQL com RAG",
    description=(
        "API para conversão de perguntas em linguagem natural para SQL, "
        "utilizando DeepSeek R1 32B via Ollama com RAG de metadados via ChromaDB."
    ),
    version="1.0.0",
    lifespan=lifespan,
)

# CORS — ajuste as origens conforme seu frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],        # em produção, liste apenas os domínios permitidos
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ═════════════════════════════════════════════════════════════════════════════
# ENDPOINTS
# ═════════════════════════════════════════════════════════════════════════════

@app.post(
    "/session",
    response_model=SessionCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Criar nova sessão de conversa",
    tags=["Sessão"],
)
def create_session() -> SessionCreatedResponse:
    """
    Cria uma nova sessão de conversa e retorna o `session_id`.

    Guarde o `session_id` retornado — você precisará dele em todo
    request ao endpoint `/query` para manter o histórico da conversa.

    Sessões expiram após **60 minutos de inatividade**.
    """
    session = store.create()
    return SessionCreatedResponse(
        session_id=session.session_id,
        message=(
            "Sessão criada com sucesso. "
            "Use o session_id em todas as requisições para /query."
        ),
        expires_in_minutes=SESSION_TTL_MINUTES,
    )


@app.post(
    "/query",
    response_model=QueryResponse,
    summary="Enviar pergunta em linguagem natural",
    tags=["Consulta"],
)
def query(request: QueryRequest) -> QueryResponse:
    """
    Converte uma pergunta em linguagem natural para SQL e executa no banco.

    - O histórico da sessão é usado automaticamente como contexto.
    - Se a query gerada tiver erro, o sistema tentará corrigi-la automaticamente
      (até 3 tentativas).
    - Apenas queries `SELECT` são permitidas. Comandos destrutivos são bloqueados.

    **Exemplo de uso em sequência:**
    ```
    POST /query  { "session_id": "...", "question": "Quais os clientes ativos?" }
    POST /query  { "session_id": "...", "question": "E quantos deles são do SP?" }
    ```
    A segunda pergunta entenderá o contexto de "deles" graças ao histórico.
    """
    # Valida e busca a sessão
    session = store.get_or_raise(request.session_id)

    # Limpa sessões expiradas de vez em quando (sem custo de agendamento)
    store.purge_expired()

    # Executa o pipeline
    result = agent.run(request.question, history=session.history)

    # Serializa as rows (SQLAlchemy Row → list)
    serialized_rows = [list(row) for row in result.get("rows", [])]

    # Atualiza o histórico e o timestamp da sessão
    current_turn = result.get("current_turn")
    if current_turn:
        session.history.append(current_turn)
    session.touch()
    
    # Salva a atualização da sessão no disco
    store.save_session(session)

    turn_number = len(session.history)

    return QueryResponse(
        session_id=request.session_id,
        question=request.question,
        sql=result.get("sql"),
        columns=result.get("columns", []),
        rows=serialized_rows,
        row_count=len(serialized_rows),
        attempts=result.get("attempts", 1),
        error=result.get("error"),
        turn_number=turn_number,
        answer=result.get("answer"),
    )
class WppRequest(BaseModel):
    session_id: str = Field(
        ...,
        description="ID da sessão obtido em POST /session.",
        example="f3a2c1d0-1234-5678-abcd-ef0123456789",
    )
    question: str = Field(
        ...,
        min_length=3,
        description="Pergunta em linguagem natural.",
        example="Quais minhas vendas de hoje?",
    )
    setor: str = Field(
        ...,
        min_length=1,
        description="Setor do vendedor, que será usado para filtrar os resultados.",
        example="SUDOESTE",
    )


@app.post(
    "/wpp",
    response_model=QueryResponse,
    summary="Endpoint exclusivo para WhatsApp com filtro obrigatório por setor",
    tags=["WhatsApp"],
)
def wpp_query(request: WppRequest) -> QueryResponse:
    """
    Endpoint para uso do WhatsApp. 
    Funciona de forma similar ao `/query`, mas:
      - Injeta uma REGRA ABSOLUTA que obriga o agente a filtrar os dados pelo `setor`.
      - Exige JOIN com HANA_OSLP para aplicar o filtro.
    """
    setor_limpo = request.setor.strip()

    # Busca a sessão padrão (get_or_raise falha se a sessão não existir ou estiver expirada)
    session = store.get_or_raise(request.session_id)

    # Limpa sessões expiradas periodicamente
    store.purge_expired()

    # Regra de negócio injetada no prompt
    regra_setor = (
        f"REGRA ABSOLUTA DE SETOR: Você DEVE EXCLUSIVAMENTE filtrar os dados usando "
        f"HANA_OSLP.U_SETOR = '{setor_limpo}'. É PROIBIDO omitir este filtro. "
        f"Sempre inclua a tabela HANA_OSLP (caso não esteja, adicione-a através de JOIN pelo SlpCode). "
        f"NÃO retorne o nome do vendedor ou do setor no resultado do SELECT, pois é redundante."
    )

    # Executa o pipeline
    result = agent.run(
        request.question, 
        history=session.history, 
        extra_regras=regra_setor
    )

    # Serializa as rows (SQLAlchemy Row → list)
    serialized_rows = [list(row) for row in result.get("rows", [])]

    # Atualiza o histórico e o timestamp da sessão
    current_turn = result.get("current_turn")
    if current_turn:
        session.history.append(current_turn)
    session.touch()
    
    # Salva a atualização da sessão no disco
    store.save_session(session)

    turn_number = len(session.history)

    return QueryResponse(
        session_id=request.session_id,
        question=request.question,
        sql=result.get("sql"),
        columns=result.get("columns", []),
        rows=serialized_rows,
        row_count=len(serialized_rows),
        attempts=result.get("attempts", 1),
        error=result.get("error"),
        turn_number=turn_number,
        answer=result.get("answer"),
    )


@app.get(
    "/session/{session_id}",
    response_model=SessionHistoryResponse,
    summary="Ver histórico de uma sessão",
    tags=["Sessão"],
)
def get_session_history(session_id: str) -> SessionHistoryResponse:
    """
    Retorna todos os turnos de conversa de uma sessão.
    Útil para exibir o histórico na interface do usuário.
    """
    session = store.get_or_raise(session_id)
    summary = session.to_summary()

    history_turns = [
        SessionHistoryTurn(
            turn=i + 1,
            question=turn["question"],
            sql=turn.get("sql"),
            error=turn.get("error"),
            answer=turn.get("answer"),
        )
        for i, turn in enumerate(session.history)
    ]

    return SessionHistoryResponse(
        **summary,
        history=history_turns,
    )


@app.delete(
    "/session/{session_id}",
    response_model=SessionDeletedResponse,
    summary="Encerrar uma sessão",
    tags=["Sessão"],
)
def delete_session(session_id: str) -> SessionDeletedResponse:
    """
    Encerra a sessão e apaga todo o histórico associado.
    Chame este endpoint quando o usuário fizer logout ou fechar o chat.
    """
    deleted = store.delete(session_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Sessão '{session_id}' não encontrada ou já encerrada.",
        )
    return SessionDeletedResponse(
        session_id=session_id,
        message="Sessão encerrada e histórico apagado com sucesso.",
    )


@app.get(
    "/health",
    response_model=HealthResponse,
    summary="Health check",
    tags=["Sistema"],
)
def health_check() -> HealthResponse:
    """Verifica se a API está operacional e retorna informações do sistema."""
    return HealthResponse(
        status="ok",
        active_sessions=store.active_count,
        model=settings.OLLAMA_LLM_MODEL,
        embed_model=settings.OLLAMA_EMBED_MODEL,
        chroma_dir=settings.CHROMA_PERSIST_DIR,
    )
