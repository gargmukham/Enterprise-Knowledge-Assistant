from pathlib import Path
import chromadb

# Find the project root directory
BASE_DIR = Path(__file__).resolve().parents[3]

# Permanent storage location for the vector database
CHROMA_PATH = BASE_DIR / "chroma_data"

client = chromadb.PersistentClient(path=str(CHROMA_PATH))

collection = client.get_or_create_collection(
    name="enterprise_documents_v2",
    metadata={"hnsw:space": "cosine"}
)