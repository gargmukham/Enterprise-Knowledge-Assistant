from neo4j import GraphDatabase

from backend.app.core.config import settings


_driver = None


def get_driver():
    """Create the Neo4j connection once and reuse it everywhere."""

    global _driver

    if _driver is None:

        if not settings.neo4j_password:
            raise RuntimeError("NEO4J_PASSWORD is missing in .env")

        _driver = GraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_user, settings.neo4j_password)
        )

    return _driver


def init_graph():
    """Check the connection and create uniqueness rules (run at startup)."""

    driver = get_driver()
    driver.verify_connectivity()

    with driver.session() as session:
        session.run(
            "CREATE CONSTRAINT entity_key IF NOT EXISTS "
            "FOR (e:Entity) REQUIRE e.key IS UNIQUE"
        )
        session.run(
            "CREATE CONSTRAINT document_id IF NOT EXISTS "
            "FOR (d:Document) REQUIRE d.document_id IS UNIQUE"
        )
        session.run(
            "CREATE CONSTRAINT chunk_vector_id IF NOT EXISTS "
            "FOR (c:Chunk) REQUIRE c.vector_id IS UNIQUE"
        )


def close_driver():

    global _driver

    if _driver is not None:
        _driver.close()
        _driver = None
