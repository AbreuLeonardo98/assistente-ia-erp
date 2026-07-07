"""
vector_store.py
---------------
Script de ingestão de metadados (ETL).

Usa a API NATIVA do chromadb (sem langchain-chroma wrapper)
para máxima compatibilidade entre versões.

Fluxo:
  1. Conecta ao banco SQL via SQLAlchemy.
  2. Executa EXCLUSIVAMENTE a query do dicionário de dados.
  3. Para cada linha, concatena resumo + DDL (CREATE TABLE).
  4. Gera embeddings com nomic-embed-text via Ollama.
  5. Persiste tudo no ChromaDB local.

Uso:
  python vector_store.py          → ingere/atualiza todos os documentos
  python vector_store.py --reset  → limpa a coleção e re-ingere do zero
"""

import argparse
import logging
import sys
from typing import List, Tuple

import chromadb
from langchain_ollama import OllamaEmbeddings
from sqlalchemy import create_engine, text

from config import get_settings

# ─── Logger ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s – %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("vector_store")

# ─── Query exclusiva do dicionário de dados ───────────────────────────────────
DICIONARIO_QUERY = "SELECT dados, resumo, nomeTabela FROM dicionario_dados"


def _fetch_metadata_rows(settings) -> List[dict]:
    """
    Conecta ao banco SQL e executa a query do dicionário de dados.
    Retorna uma lista de dicionários com as colunas: dados, resumo, nomeTabela.
    """
    logger.info("Conectando ao banco de dados para buscar metadados...")
    engine = create_engine(settings.get_database_url(), echo=False)

    rows = []
    try:
        with engine.connect() as conn:
            result = conn.execute(text(DICIONARIO_QUERY))
            for row in result.mappings():
                rows.append(
                    {
                        "dados": row["dados"] or "",
                        "resumo": row["resumo"] or "",
                        "nomeTabela": row["nomeTabela"] or "",
                    }
                )
    except Exception as exc:
        logger.error(f"Falha ao executar query no banco de dados: {exc}")
        raise

    logger.info(f"✓ {len(rows)} registros encontrados no dicionário de dados.")
    return rows


def _build_texts_and_ids(rows: List[dict]) -> Tuple[List[str], List[str], List[dict]]:
    """
    Transforma cada linha do dicionário em texto para embedding, ID e metadata.
    """
    texts     = []
    ids       = []
    metadatas = []

    for row in rows:
        nome_tabela = row["nomeTabela"].strip()
        resumo      = row["resumo"].strip()
        dados_ddl   = row["dados"].strip()

        if not nome_tabela:
            logger.warning("Linha ignorada: campo 'nomeTabela' está vazio.")
            continue

        text_content = (
            f"Tabela: {nome_tabela}\n\n"
            f"Resumo:\n{resumo}\n\n"
            f"DDL (CREATE TABLE):\n{dados_ddl}"
        )

        texts.append(text_content)
        ids.append(nome_tabela)
        metadatas.append({"nomeTabela": nome_tabela, "resumo": resumo})

    logger.info(f"✓ {len(texts)} documentos preparados para indexação.")
    return texts, ids, metadatas


def _get_chroma_client(settings) -> chromadb.PersistentClient:
    """Retorna um PersistentClient do ChromaDB."""
    return chromadb.PersistentClient(path=settings.CHROMA_PERSIST_DIR)


def _get_embeddings_model(settings) -> OllamaEmbeddings:
    """Inicializa o modelo de embeddings via Ollama."""
    return OllamaEmbeddings(
        model=settings.OLLAMA_EMBED_MODEL,
        base_url=settings.OLLAMA_BASE_URL,
    )


def reset_collection(settings) -> None:
    """Remove completamente a coleção ChromaDB para re-ingestão limpa."""
    logger.warning(
        f"Resetando coleção '{settings.CHROMA_COLLECTION_NAME}' no ChromaDB..."
    )
    client = _get_chroma_client(settings)
    try:
        client.delete_collection(settings.CHROMA_COLLECTION_NAME)
        logger.info("✓ Coleção removida com sucesso.")
    except Exception:
        logger.info("Coleção não existia — nada a remover.")


def ingest_metadata(reset: bool = False) -> chromadb.Collection:
    """
    Pipeline completo de ingestão via API nativa do chromadb.
    Sempre recria a coleção para garantir consistência do índice HNSW.
    """
    settings = get_settings()

    # 1. Busca metadados
    rows = _fetch_metadata_rows(settings)
    if not rows:
        logger.error("Nenhum registro retornado pelo dicionário de dados. Abortando.")
        sys.exit(1)

    # 2. Prepara textos, IDs e metadados
    texts, ids, metadatas = _build_texts_and_ids(rows)
    if not texts:
        logger.error("Nenhum documento válido gerado.")
        sys.exit(1)

    # 3. Gera embeddings via Ollama
    logger.info(f"Gerando embeddings para {len(texts)} documentos...")
    embed_model = _get_embeddings_model(settings)
    embeddings  = embed_model.embed_documents(texts)
    logger.info("✓ Embeddings gerados.")

    # 4. Cria (ou recria) a coleção no ChromaDB
    client = _get_chroma_client(settings)

    # Sempre deleta e recria para garantir índice HNSW limpo
    try:
        client.delete_collection(settings.CHROMA_COLLECTION_NAME)
        logger.info("Coleção anterior removida.")
    except Exception:
        pass

    collection = client.create_collection(
        name=settings.CHROMA_COLLECTION_NAME,
        metadata={"hnsw:space": "cosine"},
    )

    # 5. Adiciona documentos com embeddings pré-computados
    logger.info(f"Adicionando {len(texts)} documentos ao ChromaDB...")
    collection.add(
        ids=ids,
        embeddings=embeddings,
        documents=texts,
        metadatas=metadatas,
    )

    count = collection.count()
    logger.info(f"✓ Ingestão concluída! {count} documento(s) indexado(s).")
    return collection


def load_vector_store():
    """
    Retorna a coleção ChromaDB de metadados para consulta.
    Usa API nativa — sem wrapper langchain-chroma.
    """
    settings = get_settings()
    client   = _get_chroma_client(settings)

    try:
        collection = client.get_collection(settings.CHROMA_COLLECTION_NAME)
        count = collection.count()
        logger.info(
            f"✓ Coleção '{settings.CHROMA_COLLECTION_NAME}' carregada "
            f"({count} documento(s))."
        )
        return collection, _get_embeddings_model(settings)
    except Exception as exc:
        raise RuntimeError(
            f"Coleção '{settings.CHROMA_COLLECTION_NAME}' não encontrada. "
            "Execute: python vector_store.py"
        ) from exc


# ─── Entry-point CLI ──────────────────────────────────────────────────────────
if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Ingestão de metadados do dicionário de dados no ChromaDB."
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Limpa a coleção ChromaDB antes de re-ingerir (padrão: sempre recria).",
    )
    args = parser.parse_args()
    ingest_metadata(reset=args.reset)
