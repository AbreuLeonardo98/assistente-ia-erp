from sqlalchemy import create_engine, text
from config import get_settings

engine = create_engine(get_settings().get_database_url())
with engine.connect() as conn:
    res = conn.execute(text("SELECT dados FROM dicionario_dados WHERE nomeTabela='HANA_TBCIDADE'")).scalar()
    print("--- DDL INICIO ---")
    print(res)
    print("--- DDL FIM ---")
