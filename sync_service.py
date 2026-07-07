"""
sync_service.py
---------------
Serviço contínuo para sincronização diária de regras de negócio, 
tabelas e exemplos no banco vetorial ChromaDB.

Ideal para rodar em background no Linux (via Systemd, Docker ou Screen/Tmux).
"""

import time
import logging
import schedule
from datetime import datetime

# Importa as rotinas de sincronização
from update_regras import update_db
from vector_store import ingest_metadata
from examples_store import ingest_examples

# ─── Logger ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s – %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("sync_service")

def job_sincronizacao():
    """Função que agrupa e executa as 3 etapas de sincronização."""
    logger.info("==================================================")
    logger.info("🔄 Iniciando sincronização diária agendada...")
    logger.info("==================================================")
    
    try:
        # 1. Atualiza as regras de negócio no banco de dados
        logger.info("[Etapa 1/3] Atualizando regras de negócio no banco...")
        update_db()
        
        # 2. Re-ingere o dicionário de dados / metadados no ChromaDB
        logger.info("[Etapa 2/3] Atualizando metadados das tabelas no ChromaDB...")
        ingest_metadata(reset=True)
        
        # 3. Re-ingere os exemplos few-shot no ChromaDB
        logger.info("[Etapa 3/3] Atualizando exemplos no ChromaDB...")
        ingest_examples(reset=True)
        
        logger.info("✅ Sincronização diária concluída com sucesso!")
        
    except Exception as exc:
        logger.error(f"❌ Erro durante a sincronização diária: {exc}", exc_info=True)
    
    logger.info("==================================================")

def main():
    # Agenda o job para rodar todos os dias às 07:00 da manhã
    horario_agendado = "07:00"
    schedule.every().day.at(horario_agendado).do(job_sincronizacao)
    
    logger.info(f"🚀 Serviço de Sincronização Iniciado.")
    logger.info(f"⏰ Agendado para rodar diariamente às {horario_agendado}.")
    logger.info("Aguardando o próximo horário agendado... (Pressione Ctrl+C para sair)")
    
    try:
        while True:
            schedule.run_pending()
            time.sleep(60) # Verifica a cada 60 segundos
    except KeyboardInterrupt:
        logger.info("🛑 Serviço interrompido pelo usuário.")

if __name__ == "__main__":
    main()
