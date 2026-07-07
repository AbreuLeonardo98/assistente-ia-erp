from config import get_settings
import chromadb

settings = get_settings()
client = chromadb.PersistentClient(path=settings.CHROMA_PERSIST_DIR)
c = client.get_collection(settings.CHROMA_COLLECTION_NAME)
ids = c.get()['ids']
print(f"Total tabelas no ChromaDB: {len(ids)}")
print("Lista de Tabelas:")
for name in sorted(ids):
    print(f"- {name}")
