"""ChromaDB store. It only holds vectors: the text is in SQLite, so it can always be rebuilt."""
import threading

import embedding
from database import ECHO_DIR

lock = threading.RLock()
_collection = None


def collection():
    global _collection
    with lock:
        if _collection is None:
            import chromadb
            from chromadb.config import Settings
            path = ECHO_DIR / "chroma"
            path.mkdir(parents=True, exist_ok=True)
            client = chromadb.PersistentClient(str(path), settings=Settings(anonymized_telemetry=False))
            name = f"passages_{embedding.MODEL_ID}"  # vectors of different models cannot be mixed
            for old in client.list_collections():
                if old.name != name:
                    client.delete_collection(old.name)
            _collection = client.get_or_create_collection(
                name, embedding_function=None, configuration={"hnsw": {"space": "cosine"}}
            )
        return _collection


def add(user_id, book_id, chunk_ids, vectors):
    with lock:
        collection().upsert(
            ids=[str(i) for i in chunk_ids], embeddings=vectors,
            metadatas=[{"user_id": user_id, "book_id": book_id}] * len(chunk_ids)
        )


def remove_book(book_id):
    with lock:
        collection().delete(where={"book_id": book_id})


def get(chunk_ids):
    """{chunk_id: vector} for the ones that exist."""
    with lock:
        found = collection().get(ids=[str(i) for i in chunk_ids], include=["embeddings"])
    return {int(i): v for i, v in zip(found["ids"], found["embeddings"])}


def search(user_id, vector, limit, book_ids=None):
    where = {"user_id": user_id}
    if book_ids is not None:
        where = {"$and": [where, {"book_id": {"$in": book_ids}}]}
    with lock:
        found = collection().query(query_embeddings=vector, n_results=limit, where=where, include=["distances"])
    return [(int(i), 1 - d) for i, d in zip(found["ids"][0], found["distances"][0])]


def count():
    with lock:
        return collection().count()
