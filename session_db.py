import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from sqlalchemy import Column, String, Text, DateTime, create_engine
from sqlalchemy.orm import declarative_base, sessionmaker
from fastapi import HTTPException, status

logger = logging.getLogger("session_db")

Base = declarative_base()

# Tempo máximo de inatividade antes de uma sessão expirar (em minutos)
SESSION_TTL_MINUTES: int = 60

class SessionRecord(Base):
    __tablename__ = "sessions"
    session_id = Column(String, primary_key=True, index=True)
    history_json = Column(Text, default="[]")
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    last_activity = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class SessionData:
    """Dados de uma sessão ativa em memória (interface mantida)."""

    def __init__(self, session_id: str, history: List[dict] = None, created_at: datetime = None, last_activity: datetime = None):
        self.session_id: str = session_id
        self.history: List[dict] = history if history is not None else []
        self.created_at: datetime = created_at if created_at else datetime.now(timezone.utc)
        self.last_activity: datetime = last_activity if last_activity else datetime.now(timezone.utc)

    def touch(self) -> None:
        """Atualiza o timestamp de última atividade."""
        self.last_activity = datetime.now(timezone.utc)

    def is_expired(self, ttl_minutes: int = SESSION_TTL_MINUTES) -> bool:
        """Verifica se a sessão expirou por inatividade."""
        # Garante que datetime seja aware para comparação
        now = datetime.now(timezone.utc)
        
        # Caso sqlite tenha retornado um datetime sem timezone
        last_act = self.last_activity
        if last_act.tzinfo is None:
            last_act = last_act.replace(tzinfo=timezone.utc)
            
        deadline = last_act + timedelta(minutes=ttl_minutes)
        return now > deadline

    def to_summary(self) -> dict:
        return {
            "session_id": self.session_id,
            "turn_count": len(self.history),
            "created_at": self.created_at.isoformat(),
            "last_activity": self.last_activity.isoformat(),
            "expires_at": (
                self.last_activity + timedelta(minutes=SESSION_TTL_MINUTES)
            ).isoformat(),
        }


class SessionStore:
    """
    Armazenamento thread-safe de sessões usando SQLite local.
    Ideal para resolver problemas de acesso por múltiplos workers e persistência confiável.
    """

    def __init__(self, db_url: str = "sqlite:///sessions.db"):
        self.engine = create_engine(
            db_url, 
            connect_args={"check_same_thread": False} # Permite threads no sqlite (útil p/ FastAPI)
        )
        Base.metadata.create_all(bind=self.engine)
        self.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)
        
        # Opcionalmente limpa expiradas na inicialização
        self.purge_expired()

    # Como o SessionData é mantido em memória pela request (api.py), 
    # precisamos manter uma referência ou sincronizar.
    # A API atual chama .touch() e .history.append() e DEPOIS chama save_session().
    # Então a gente mantém um cache temporário na própria request ou só serializa de volta no save.
    
    # Para ser drop-in replacement da versão antiga sem quebrar cache de requests em paralelo:
    def __init_cache(self):
        # Nós NÃO usaremos cache global! Lemos direto do banco e retornamos um objeto SessionData.
        pass

    def create(self) -> SessionData:
        session_id = str(uuid.uuid4())
        session_data = SessionData(session_id)
        
        with self.SessionLocal() as db:
            record = SessionRecord(
                session_id=session_data.session_id,
                history_json="[]",
                created_at=session_data.created_at,
                last_activity=session_data.last_activity
            )
            db.add(record)
            db.commit()
            
        logger.info(f"Sessão criada (DB): {session_id}")
        return session_data

    def get(self, session_id: str) -> Optional[SessionData]:
        with self.SessionLocal() as db:
            record = db.query(SessionRecord).filter(SessionRecord.session_id == session_id).first()
            if not record:
                return None
            
            # Reconstrói objeto SessionData a partir do banco
            history = json.loads(record.history_json) if record.history_json else []
            
            # Adiciona fuso horário UTC (SQLite descarta info de fuso)
            created_at = record.created_at.replace(tzinfo=timezone.utc) if record.created_at else None
            last_activity = record.last_activity.replace(tzinfo=timezone.utc) if record.last_activity else None
            
            session_data = SessionData(
                session_id=record.session_id,
                history=history,
                created_at=created_at,
                last_activity=last_activity
            )
            
            if session_data.is_expired():
                db.delete(record)
                db.commit()
                logger.info(f"Sessão expirada e removida (DB): {session_id}")
                return None
                
            return session_data

    def get_or_raise(self, session_id: str) -> SessionData:
        session = self.get(session_id)
        if not session:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=(
                    f"Sessão '{session_id}' não encontrada ou expirada. "
                    "Crie uma nova sessão com POST /session."
                ),
            )
        return session

    def save_session(self, session_data: SessionData) -> None:
        """Salva explicitamente o estado atualizado no disco/banco."""
        with self.SessionLocal() as db:
            record = db.query(SessionRecord).filter(SessionRecord.session_id == session_data.session_id).first()
            if record:
                record.history_json = json.dumps(session_data.history, ensure_ascii=False)
                # Garante salvar como timezone naive pro sqlite ou mantem como UTC
                record.last_activity = session_data.last_activity
                db.commit()

    def delete(self, session_id: str) -> bool:
        with self.SessionLocal() as db:
            record = db.query(SessionRecord).filter(SessionRecord.session_id == session_id).first()
            if record:
                db.delete(record)
                db.commit()
                logger.info(f"Sessão encerrada (DB): {session_id}")
                return True
            return False

    def purge_expired(self) -> int:
        """Remove todas as sessões expiradas. Retorna quantas foram removidas."""
        now = datetime.now(timezone.utc)
        deadline = now - timedelta(minutes=SESSION_TTL_MINUTES)
        
        # SQLAlchemy suporta filtros simples em datetime.
        # No SQLite as datas são salvas como strings isoformat.
        with self.SessionLocal() as db:
            # Selecionamos todas para verificar programaticamente devido ao timezone
            records = db.query(SessionRecord).all()
            expired_count = 0
            for record in records:
                last_act = record.last_activity
                if last_act.tzinfo is None:
                    last_act = last_act.replace(tzinfo=timezone.utc)
                
                if last_act < deadline:
                    db.delete(record)
                    expired_count += 1
                    
            if expired_count > 0:
                db.commit()
                logger.info(f"Purge (DB): {expired_count} sessão(ões) expirada(s) removida(s).")
            return expired_count

    @property
    def active_count(self) -> int:
        # Simplificado para apenas verificar no DB
        with self.SessionLocal() as db:
            count = db.query(SessionRecord).count()
            return count
