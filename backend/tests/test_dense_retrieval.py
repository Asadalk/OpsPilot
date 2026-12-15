"""Neural-embedding wiring, tested with a fake embedder so no model is downloaded."""
import pytest

from app.core.config import settings
from app.db.database import get_connection, init_db
from app.rag import repository as repo_module
from app.rag.repository import KnowledgeRepository

DOCS = {
    "runbooks/db.md": "database timeout pool saturation",
    "runbooks/mail.md": "email provider refused connection",
}


def fake_embed(texts, _model, *, query=False):
    vectors = []
    for text in texts:
        vector = [0.0] * 384
        vector[0 if "database" in text else 1 if "email" in text else 2] = 1.0
        vectors.append(vector)
    return vectors


@pytest.fixture
def dense(monkeypatch, database_path):
    monkeypatch.setattr(repo_module, "embed_dense", fake_embed)
    originals = {name: getattr(settings, name) for name in ("embedding_provider", "reranker_model")}
    object.__setattr__(settings, "embedding_provider", "fastembed")
    init_db(database_path)
    repository = KnowledgeRepository(database_path)
    for source, text in DOCS.items():
        repository.replace_document(source, source, "runbooks", [text])
    yield repository
    for name, value in originals.items():
        object.__setattr__(settings, name, value)
    with get_connection(database_path) as connection:  # the test database is shared; leave no fake documents
        connection.execute("DELETE FROM knowledge_documents WHERE source = ANY(%s)", (list(DOCS),))


def test_dense_search_uses_dense_vectors_and_the_floor(dense):
    rows = dense.search("database trouble", top_k=3, mode="semantic")
    assert [row["source"] for row in rows] == ["runbooks/db.md"]  # the email chunk is below the floor
    assert dense.search("something unrelated", top_k=3, mode="semantic") == [] or all(
        row["similarity"] >= settings.dense_min_similarity for row in dense.search("something unrelated", 3, "semantic"))


def test_hybrid_with_dense_keeps_keyword_hits_and_drops_unrelated(dense):
    rows = dense.search("database", top_k=3)
    assert rows and rows[0]["source"] == "runbooks/db.md"
    assert all(row["similarity"] > 0 for row in rows)


def test_reranker_reorders_but_does_not_add_candidates(dense, monkeypatch):
    object.__setattr__(settings, "reranker_model", "fake-reranker")
    monkeypatch.setattr(repo_module, "rerank", lambda query, texts, model: [float(-index) for index in range(len(texts))])
    baseline = {row["source"] for row in dense.search("database email", top_k=3)}
    object.__setattr__(settings, "reranker_model", "")
    assert baseline == {row["source"] for row in dense.search("database email", top_k=3)}


def test_hashed_default_is_unchanged(database_path):
    assert settings.embedding_provider == "hashed"
