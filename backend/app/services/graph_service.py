import asyncio
import re

from backend.app.core.config import settings
from backend.app.core.graph_client import get_driver
from backend.app.services.ai_service import extract_graph


# ==========================================
# 1. CLEAN WHAT THE LLM RETURNED
# ==========================================

def _make_key(name: str) -> str:
    """'  Finance   Team ' and 'finance team' become the same node."""
    return re.sub(r"\s+", " ", str(name)).strip().lower()


def _clean_graph(raw: dict):
    """Turn raw LLM JSON into safe entity and relationship lists."""

    entities = {}
    relationships = []

    for item in raw.get("entities") or []:

        if not isinstance(item, dict):
            continue

        name = str(item.get("name", "")).strip()[:200]

        if len(name) < 2:
            continue

        key = _make_key(name)

        entity_type = str(item.get("type", "OTHER")).strip().upper()[:50]

        entities.setdefault(key, {
            "key": key,
            "name": name,
            "type": entity_type or "OTHER"
        })

    for item in raw.get("relationships") or []:

        if not isinstance(item, dict):
            continue

        source_name = str(item.get("source", "")).strip()
        target_name = str(item.get("target", "")).strip()

        source_key = _make_key(source_name)
        target_key = _make_key(target_name)

        if len(source_key) < 2 or len(target_key) < 2:
            continue

        if source_key == target_key:
            continue

        relation = re.sub(
            r"[^A-Z0-9]+", "_", str(item.get("type", "")).upper()
        ).strip("_")[:60] or "RELATED_TO"

        # make sure both ends exist as entities
        for key, original in (
            (source_key, source_name),
            (target_key, target_name)
        ):
            entities.setdefault(key, {
                "key": key,
                "name": original[:200],
                "type": "OTHER"
            })

        relationships.append({
            "source_key": source_key,
            "target_key": target_key,
            "type": relation
        })

    return list(entities.values()), relationships


# ==========================================
# 2. WRITE ONE DOCUMENT INTO NEO4J
# ==========================================

def _write_document_graph(document_id: int, title: str, rows: list[dict]):

    def work(tx):

        tx.run(
            "MERGE (d:Document {document_id: $document_id}) "
            "SET d.title = $title",
            document_id=document_id,
            title=title
        )

        for row in rows:

            tx.run(
                """
                MATCH (d:Document {document_id: $document_id})
                MERGE (c:Chunk {vector_id: $vector_id})
                SET c.chunk_index = $chunk_index,
                    c.document_id = $document_id
                MERGE (d)-[:HAS_CHUNK]->(c)
                """,
                document_id=document_id,
                vector_id=row["vector_id"],
                chunk_index=row["chunk_index"]
            )

            if row["entities"]:
                tx.run(
                    """
                    MATCH (c:Chunk {vector_id: $vector_id})
                    UNWIND $entities AS e
                    MERGE (n:Entity {key: e.key})
                      ON CREATE SET n.name = e.name, n.type = e.type
                    MERGE (c)-[:MENTIONS]->(n)
                    """,
                    vector_id=row["vector_id"],
                    entities=row["entities"]
                )

            if row["relationships"]:
                tx.run(
                    """
                    UNWIND $rels AS r
                    MATCH (a:Entity {key: r.source_key})
                    MATCH (b:Entity {key: r.target_key})
                    MERGE (a)-[:RELATED_TO {
                        type: r.type,
                        document_id: $document_id
                    }]->(b)
                    """,
                    rels=row["relationships"],
                    document_id=document_id
                )

    with get_driver().session() as session:
        session.execute_write(work)


# ==========================================
# 3. BUILD GRAPH FOR A DOCUMENT (runs in background)
# ==========================================

async def build_document_graph(
    document_id: int,
    title: str,
    chunks: list[str],
    vector_ids: list[str]
):

    if not settings.graph_enabled:
        return

    try:

        rows = []

        for index, (text, vector_id) in enumerate(zip(chunks, vector_ids)):

            if index >= settings.graph_max_chunks_per_doc:
                print(
                    f"Graph: limit of {settings.graph_max_chunks_per_doc} "
                    f"chunks reached for document {document_id}"
                )
                break

            try:
                raw = await extract_graph(text)
                entities, relationships = _clean_graph(raw)

            except Exception as exc:
                print(f"Graph: extraction failed for chunk {index}:", exc)
                entities, relationships = [], []

            rows.append({
                "vector_id": vector_id,
                "chunk_index": index,
                "entities": entities,
                "relationships": relationships
            })

        await asyncio.to_thread(
            _write_document_graph, document_id, title, rows
        )

        print(f"Graph built for document {document_id} ({len(rows)} chunks)")

    except Exception as exc:
        print(f"Graph build failed for document {document_id}:", exc)


# ==========================================
# 4. DELETE A DOCUMENT'S GRAPH DATA
# ==========================================

def delete_document_graph(document_id: int):

    if not settings.graph_enabled:
        return

    def work(tx):
        tx.run(
            "MATCH ()-[r:RELATED_TO {document_id: $id}]->() DELETE r",
            id=document_id
        )
        tx.run(
            "MATCH (c:Chunk {document_id: $id}) DETACH DELETE c",
            id=document_id
        )
        tx.run(
            "MATCH (d:Document {document_id: $id}) DETACH DELETE d",
            id=document_id
        )
        # remove entities that no chunk or relationship uses any more
        tx.run("MATCH (e:Entity) WHERE NOT (e)--() DELETE e")

    with get_driver().session() as session:
        session.execute_write(work)


# ==========================================
# 5. SEARCH THE GRAPH (used when answering questions)
# ==========================================

def search_graph(question: str, vector_ids: list[str], limit: int = 20):
    """
    Find graph facts related to a question:
      1) entities mentioned inside the chunks ChromaDB found
      2) entities whose name appears in the question itself
    then return the relationships around those entities.
    """

    if not settings.graph_enabled:
        return []

    keys = set()

    with get_driver().session() as session:

        if vector_ids:
            result = session.run(
                """
                MATCH (c:Chunk)-[:MENTIONS]->(e:Entity)
                WHERE c.vector_id IN $vector_ids
                RETURN DISTINCT e.key AS key
                """,
                vector_ids=vector_ids
            )
            keys.update(record["key"] for record in result)

        result = session.run(
            """
            MATCH (e:Entity)
            WHERE char_length(e.key) >= 3 AND $question CONTAINS e.key
            RETURN e.key AS key
            """,
            question=question.lower()
        )
        keys.update(record["key"] for record in result)

        if not keys:
            return []

        result = session.run(
            """
            MATCH (e:Entity)-[r:RELATED_TO]-(o:Entity)
            WHERE e.key IN $keys
            RETURN DISTINCT
                startNode(r).name AS source,
                r.type AS relation,
                endNode(r).name AS target,
                r.document_id AS document_id
            LIMIT $limit
            """,
            keys=list(keys),
            limit=limit
        )

        return [
            {
                "source": record["source"],
                "relation": record["relation"].replace("_", " ").lower(),
                "target": record["target"],
                "document_id": record["document_id"]
            }
            for record in result
        ]


# ==========================================
# 6. GRAPH OVERVIEW + STATS (for checking / frontend)
# ==========================================

def get_graph_overview(limit: int = 100):

    with get_driver().session() as session:

        result = session.run(
            """
            MATCH (a:Entity)-[r:RELATED_TO]->(b:Entity)
            RETURN a.name AS source, a.type AS source_type,
                   r.type AS relation,
                   b.name AS target, b.type AS target_type,
                   r.document_id AS document_id
            LIMIT $limit
            """,
            limit=limit
        )

        nodes = {}
        edges = []

        for record in result:
            nodes[record["source"]] = record["source_type"]
            nodes[record["target"]] = record["target_type"]
            edges.append({
                "source": record["source"],
                "relation": record["relation"],
                "target": record["target"],
                "document_id": record["document_id"]
            })

    return {
        "nodes": [{"name": n, "type": t} for n, t in nodes.items()],
        "edges": edges
    }


def get_graph_stats():

    queries = {
        "documents": "MATCH (n:Document) RETURN count(n) AS n",
        "chunks": "MATCH (n:Chunk) RETURN count(n) AS n",
        "entities": "MATCH (n:Entity) RETURN count(n) AS n",
        "relationships": "MATCH ()-[r:RELATED_TO]->() RETURN count(r) AS n"
    }

    stats = {}

    with get_driver().session() as session:
        for name, query in queries.items():
            stats[name] = session.run(query).single()["n"]

    return stats
