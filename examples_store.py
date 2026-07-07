"""
examples_store.py
-----------------
Script de ingestão de exemplos Few-Shot via API nativa do chromadb.

Usa chromadb diretamente (sem langchain-chroma wrapper)
para máxima compatibilidade entre versões.

Fluxo:
  1. Conecta ao banco SQL via SQLAlchemy.
  2. Lê todos os pares (pergunta, ComandoSQL) da LOG_AUDITORIA_IA.
  3. Gera embeddings da coluna 'pergunta' com nomic-embed-text.
  4. Persiste em uma coleção ChromaDB separada da de metadados.

Uso:
  python examples_store.py           → ingere/atualiza exemplos
  python examples_store.py --reset   → limpa e re-ingere do zero
  python examples_store.py --stats   → exibe estatísticas da coleção atual
"""

import argparse
import hashlib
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
logger = logging.getLogger("examples_store")

EXAMPLES_QUERY = """
    SELECT pergunta, ComandoSQL
    FROM LOG_AUDITORIA_IA
    WHERE pergunta   IS NOT NULL
      AND ComandoSQL IS NOT NULL
      AND LEN(LTRIM(RTRIM(pergunta)))   > 5
      AND LEN(LTRIM(RTRIM(ComandoSQL))) > 10
"""

LOCAL_EXAMPLES = [
    (
        "traga qual cliente mais comprou do setor 110 em 2026",
        """
        SELECT TOP 1
            c.id_cliente, c.nome_cliente, SUM(i.quantidade * i.preco_unitario) AS Total
        FROM tabela_vendas v
        INNER JOIN tabela_itens_venda i ON v.id_venda = i.id_venda
        INNER JOIN tabela_clientes c ON v.id_cliente = c.id_cliente
        INNER JOIN tabela_vendedores vend ON v.id_vendedor = vend.id_vendedor
        WHERE vend.setor = '110' AND YEAR(v.data_venda) = 2026 AND v.status_cancelado = 'N'
        GROUP BY c.id_cliente, c.nome_cliente
        ORDER BY Total DESC
        """
    ),
    (
        "qual foi o total de vendas do grupo exemplo em maio de 2025?",
        """
        SELECT SUM(i.quantidade * i.preco_unitario) AS FaturamentoGrupo
        FROM tabela_vendas v
        INNER JOIN tabela_itens_venda i ON v.id_venda = i.id_venda
        INNER JOIN tabela_produtos p ON i.id_produto = p.id_produto
        INNER JOIN tabela_grupos_produto g ON p.id_grupo = g.id_grupo
        WHERE g.descricao_grupo LIKE '%grupo_exemplo%'
          AND v.data_venda BETWEEN '2025-05-01' AND '2025-05-31'
          AND v.status_cancelado = 'N'
        """
    )
]


def _make_id(pergunta: str) -> str:
    return hashlib.sha256(pergunta.strip().lower().encode("utf-8")).hexdigest()[:32]


def _fetch_examples(settings) -> List[Tuple[str, str]]:
    logger.info("Buscando exemplos em LOG_AUDITORIA_IA...")
    engine = create_engine(settings.get_database_url(), echo=False)

    rows   = []
    seen   = set()

    with engine.connect() as conn:
        result = conn.execute(text(EXAMPLES_QUERY))
        for row in result.mappings():
            pergunta = (row["pergunta"]   or "").strip()
            sql_cmd  = (row["ComandoSQL"] or "").strip()
            if not pergunta or not sql_cmd:
                continue
            doc_id = _make_id(pergunta)
            if doc_id in seen:
                continue
            seen.add(doc_id)
            rows.append((pergunta, sql_cmd))

    logger.info(f"✓ {len(rows)} exemplos únicos encontrados no banco.")
    
    # Adiciona os exemplos fixos locais que nós mapeamos
    for p, s in LOCAL_EXAMPLES:
        doc_id = _make_id(p)
        if doc_id not in seen:
            seen.add(doc_id)
            rows.append((p.strip(), s.strip()))
            
    logger.info(f"✓ Total final de {len(rows)} exemplos carregados para RAG.")
    return rows


def _get_chroma_client(settings) -> chromadb.PersistentClient:
    return chromadb.PersistentClient(path=settings.CHROMA_PERSIST_DIR)


def _get_embeddings_model(settings) -> OllamaEmbeddings:
    return OllamaEmbeddings(
        model=settings.OLLAMA_EMBED_MODEL,
        base_url=settings.OLLAMA_BASE_URL,
    )


def ingest_examples(reset: bool = False) -> chromadb.Collection:
    """
    Pipeline completo de ingestão de exemplos few-shot via API nativa do chromadb.
    Sempre recria a coleção para garantir consistência.
    """
    settings = get_settings()

    rows = _fetch_examples(settings)
    if not rows:
        logger.error("Nenhum exemplo encontrado em LOG_AUDITORIA_IA.")
        sys.exit(1)

    perguntas = [r[0] for r in rows]
    sqls      = [r[1] for r in rows]
    ids       = [_make_id(p) for p in perguntas]
    metadatas = [{"sql": s} for s in sqls]

    # Gera embeddings das perguntas
    logger.info(f"Gerando embeddings para {len(perguntas)} perguntas...")
    embed_model = _get_embeddings_model(settings)
    embeddings  = embed_model.embed_documents(perguntas)
    logger.info("✓ Embeddings gerados.")

    # Cria (ou recria) a coleção
    client = _get_chroma_client(settings)

    try:
        client.delete_collection(settings.EXAMPLES_COLLECTION_NAME)
        logger.info("Coleção anterior de exemplos removida.")
    except Exception:
        pass

    collection = client.create_collection(
        name=settings.EXAMPLES_COLLECTION_NAME,
        metadata={"hnsw:space": "cosine"},
    )

    collection.add(
        ids=ids,
        embeddings=embeddings,
        documents=perguntas,
        metadatas=metadatas,
    )

    count = collection.count()
    logger.info(f"✓ {count} exemplo(s) indexado(s) com sucesso.")
    return collection


def load_examples_store():
    """
    Retorna a coleção ChromaDB de exemplos para consulta.
    Retorna (collection, embed_model) ou (None, None) se não existir.
    """
    settings = get_settings()
    client   = _get_chroma_client(settings)

    try:
        collection = client.get_collection(settings.EXAMPLES_COLLECTION_NAME)
        count = collection.count()
        logger.info(f"✓ {count} exemplo(s) few-shot carregado(s).")
        return collection, _get_embeddings_model(settings)
    except Exception:
        logger.warning(
            "Coleção de exemplos não encontrada. "
            "Execute: python examples_store.py"
        )
        return None, None


def show_stats() -> None:
    settings = get_settings()
    try:
        client     = _get_chroma_client(settings)
        collection = client.get_collection(settings.EXAMPLES_COLLECTION_NAME)
        print(f"\n📊 Coleção '{settings.EXAMPLES_COLLECTION_NAME}':")
        print(f"   Total de exemplos indexados: {collection.count()}")
        print(f"   Diretório ChromaDB: {settings.CHROMA_PERSIST_DIR}")
        print(f"   Top-K configurado: {settings.EXAMPLES_TOP_K} exemplos por consulta\n")
    except Exception as exc:
        print(f"⚠️  Coleção não encontrada: {exc}")
        print("   Execute: python examples_store.py\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset", action="store_true")
    parser.add_argument("--stats", action="store_true")
    args = parser.parse_args()

    if args.stats:
        show_stats()
    else:
        ingest_examples(reset=args.reset)
