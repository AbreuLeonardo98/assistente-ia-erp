"""
config.py
---------
Gerenciamento centralizado de variáveis de ambiente e configurações do sistema.
Utiliza Pydantic Settings para validação e tipagem das configurações.
"""

import os
from functools import lru_cache
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

# Carrega o arquivo .env localizado na raiz do projeto
load_dotenv(dotenv_path=Path(__file__).parent / ".env")


class Settings:
    """
    Classe de configurações do sistema.
    Todos os valores são lidos de variáveis de ambiente (arquivo .env).
    """

    # ─── Banco de Dados SQL ─────────────────────────────────────────────────
    DB_DRIVER: str = os.getenv("DB_DRIVER", "mssql+pyodbc")
    DB_HOST: str = os.getenv("DB_HOST", "localhost")
    DB_PORT: str = os.getenv("DB_PORT", "1433")
    DB_NAME: str = os.getenv("DB_NAME", "meu_banco")
    DB_USER: str = os.getenv("DB_USER", "sa")
    DB_PASSWORD: str = os.getenv("DB_PASSWORD", "")
    DB_DRIVER_ODBC: str = os.getenv("DB_DRIVER_ODBC", "ODBC Driver 17 for SQL Server")

    # ─── Ollama ─────────────────────────────────────────────────────────────
    OLLAMA_BASE_URL: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    OLLAMA_LLM_MODEL: str = os.getenv("OLLAMA_LLM_MODEL", "deepseek-r1:32b")
    OLLAMA_EMBED_MODEL: str = os.getenv("OLLAMA_EMBED_MODEL", "nomic-embed-text")

    # ─── ChromaDB ────────────────────────────────────────────────────────────
    CHROMA_PERSIST_DIR: str = os.getenv("CHROMA_PERSIST_DIR", "./chroma_db")
    CHROMA_COLLECTION_NAME: str = os.getenv(
        "CHROMA_COLLECTION_NAME", "dicionario_dados"
    )

    # ─── RAG / Retriever ─────────────────────────────────────────────────────────
    RETRIEVER_TOP_K: int = int(os.getenv("RETRIEVER_TOP_K", "5"))

    # ─── Few-Shot Examples ───────────────────────────────────────────────────────
    EXAMPLES_COLLECTION_NAME: str = os.getenv(
        "EXAMPLES_COLLECTION_NAME", "few_shot_examples"
    )
    # Quantos exemplos similares injetar no prompt por consulta
    EXAMPLES_TOP_K: int = int(os.getenv("EXAMPLES_TOP_K", "3"))

    # ─── Self-Correction ─────────────────────────────────────────────────────────
    MAX_RETRY_ATTEMPTS: int = int(os.getenv("MAX_RETRY_ATTEMPTS", "3"))

    # ─── LLM ─────────────────────────────────────────────────────────────────
    LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "ollama") # ollama ou gemini
    GOOGLE_API_KEY: str = os.getenv("GOOGLE_API_KEY", "")
    LLM_TEMPERATURE: float = float(os.getenv("LLM_TEMPERATURE", "0.0"))
    LLM_NUM_PREDICT: int = int(os.getenv("LLM_NUM_PREDICT", "4096"))

    def get_database_url(self) -> str:
        """
        Monta a connection string do SQLAlchemy.
        Suporta os drivers mais comuns. Ajuste conforme o seu banco.
        """
        driver = self.DB_DRIVER

        if "mssql" in driver:
            # SQL Server via pyodbc
            odbc_str = (
                f"DRIVER={{{self.DB_DRIVER_ODBC}}};"
                f"SERVER={self.DB_HOST},{self.DB_PORT};"
                f"DATABASE={self.DB_NAME};"
                f"UID={self.DB_USER};"
                f"PWD={self.DB_PASSWORD};"
                "Encrypt=no;"
                "TrustServerCertificate=yes;"
            )
            from urllib.parse import quote_plus

            return f"mssql+pyodbc:///?odbc_connect={quote_plus(odbc_str)}"

        elif "postgresql" in driver or "postgres" in driver:
            return (
                f"postgresql+psycopg2://{self.DB_USER}:{self.DB_PASSWORD}"
                f"@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}"
            )

        elif "mysql" in driver:
            return (
                f"mysql+pymysql://{self.DB_USER}:{self.DB_PASSWORD}"
                f"@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}"
            )

        elif "sqlite" in driver:
            # Para SQLite, DB_NAME deve ser o caminho do arquivo
            return f"sqlite:///{self.DB_NAME}"

        else:
            raise ValueError(
                f"Driver de banco de dados não suportado: '{driver}'. "
                "Configure DB_DRIVER no .env com: mssql+pyodbc, postgresql+psycopg2, "
                "mysql+pymysql ou sqlite."
            )

    def __repr__(self) -> str:
        return (
            f"Settings("
            f"db_host={self.DB_HOST}, "
            f"db_name={self.DB_NAME}, "
            f"llm_model={self.OLLAMA_LLM_MODEL}, "
            f"embed_model={self.OLLAMA_EMBED_MODEL}, "
            f"chroma_dir={self.CHROMA_PERSIST_DIR}"
            f")"
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """
    Retorna uma instância singleton das configurações.
    O cache garante que o .env seja lido apenas uma vez.
    """
    return Settings()
