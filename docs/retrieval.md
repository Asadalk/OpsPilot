# Retrieval

## Ingestion

The source documents are Markdown files under `knowledge/`: runbooks, postmortems, and architecture notes. Ingestion runs at backend startup when `KNOWLEDGE_DIR` is set (Compose mounts `./knowledge` at `/knowledge`), or by hand with `python -m app.rag.ingest --knowledge-dir knowledge`.

Each document is processed in four steps:
1. **Clean:** collapse whitespace.
2. **Chunk:** about 110 words per chunk, with a 20-word overlap.
3. **Embed:** a hashed bag-of-words vector.
4. **Store:** in `knowledge_documents` and `knowledge_chunks`.

Re-ingesting a source replaces its chunks. A missing directory stops startup, so retrieval is never empty without anyone noticing.

## Vectors

`embed_text` (`app/rag/embeddings.py`) works like this:
- It lowercases the text, tokenizes it, drops stop words, and applies light plural stemming.
- It hashes each token with SHA-256 into one of 128 dimensions, with a ±1 sign.
- It normalizes the result.

The resulting cosine similarity is **lexical**: it rewards shared terms, not shared meaning. That choice is deliberate. It is deterministic, needs no model, and is enough for the measured benchmark (see ADR-0002).

## Search modes

| Mode | Score |
|---|---|
| `semantic` | cosine similarity of the hashed vectors (pgvector `<=>`, exact search) |
| `keyword` | share of query tokens found in the chunk, plus 0.5 if the whole query appears verbatim |
| `hybrid` (default) | 0.45 × vector score (cosine rescaled to 0–1) + 0.55 × keyword score, over 10 candidates from each mode |

In hybrid mode, a chunk with no shared term (cosine ≤ 0) and no keyword hit is dropped. Without that filter, every chunk scored at least 0.225, so even a nonsense query returned three "matches".

Exact identifiers such as `PAY-442`, `v3.8.2`, `DB_TIMEOUT`, and `ECONNRESET` are why the keyword score carries the larger weight.

## How the agent uses retrieval

- It retrieves once per run, top 3, using the request text.
- The prompt receives excerpts of at most 300 characters each, marked as untrusted data.
- The diagnosis gets a `Sources:` list. Note that this lists every retrieved source, not only the ones the model relied on.
- A retrieval failure is recorded as uncertainty and blocks action proposals. An empty result is a warning only, and it never means "no relevant guidance exists".

## Measurement

Phase 9 compared the three modes on labeled questions, and hybrid was chosen. In the deterministic component study, removing RAG drops source recall@3 from 20/20 to 0/20 on the labeled set. Live agent results with and without RAG are in [evaluation.md](evaluation.md).

## Optional neural embeddings (`EMBEDDING_PROVIDER=fastembed`)

The default above is unchanged. Setting `EMBEDDING_PROVIDER=fastembed` also stores a 384-dimension neural embedding
(`BAAI/bge-small-en-v1.5`, run locally through fastembed, no API) in `knowledge_chunks.embedding_dense` and searches
that column instead of the hashed one. Details, the measured comparison and the limits are in
[ADR-0009](adr/0009-optional-neural-embeddings.md).

- **Relevance floor.** Neural cosine similarity is high even for unrelated text, so chunks below
  `DENSE_MIN_SIMILARITY` (default 0.52) are dropped. On this 9-chunk corpus off-topic queries scored up to 0.517 and
  every benchmark query at least 0.535, a thin margin. Recalibrate when the corpus changes.
- **Hybrid scoring.** The vector part is rescaled from the floor to 1 instead of from -1..1.
- **Keyword scoring ignores stop and question words** for every provider. Before this fix, "what is the weather in
  Paris" matched every runbook through words such as "is" and "the".
- **Reranker (`RERANKER_MODEL`).** An optional cross-encoder reorders hybrid candidates. It did not improve results on
  this corpus and is off by default.
- Switching providers needs re-ingestion, which startup does anyway. Retrieval measurements: run
  `python -m app.benchmarks.retrieval_eval --out /tmp/retrieval.json` (results in `backend/benchmarks/retrieval/results/`).
