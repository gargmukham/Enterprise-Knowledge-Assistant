from backend.app.core.chroma_client import collection


def store_chunks(document_id: int, chunks: list[str], embeddings: list[list[float]]) -> list[str]:

    if len(chunks) != len(embeddings):
        raise ValueError("Chunks and embeddings count must match")

    if not chunks:
        return []

    ids = [f"doc_{document_id}_chunk_{i}" for i in range(len(chunks))]

    metadata = [
        {"document_id": str(document_id), "chunk_index": i}
        for i in range(len(chunks))
    ]

    collection.upsert(
        ids=ids,
        documents=chunks,
        embeddings=embeddings,
        metadatas=metadata
    )

    return ids


def search_chunks(query_embedding: list[float], top_k: int = 5):

    if not query_embedding:
        return []

    total = collection.count()

    if total == 0:
        return []

    results = collection.query(
        query_embeddings=[query_embedding],
        n_results=min(top_k, total),
        include=["documents", "metadatas", "distances"]
    )

    matches = []

    for i in range(len(results["ids"][0])):
        matches.append({
            "vector_id": results["ids"][0][i],
            "chunk_text": results["documents"][0][i],
            "metadata": results["metadatas"][0][i],
            "distance": results["distances"][0][i],
            "similarity": 1 - results["distances"][0][i]
        })

    return matches


def delete_document_vectors(document_id: int):
    collection.delete(where={"document_id": str(document_id)})


def get_collection_info():
    return {
        "collection_name": collection.name,
        "total_vectors": collection.count()
    }