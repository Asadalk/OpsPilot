# ADR-0009: Optional neural embeddings (fastembed, bge-small) and reranker

Status: accepted as an option, off by default (Stage 3)

## Context

ADR-0002 chose hashed bag-of-words vectors: no model, deterministic, good for exact identifiers, but blind to
paraphrase ("slow checkout charges" shares few tokens with "payment latency"). It also had a flaw found while
evaluating this change: with hashed vectors, any query with a hash collision passed the "cosine > 0" relevance
floor, and the keyword scorer counted words like "the" and "is" as overlap, so off-topic queries still returned
chunks (0 of 6 correctly empty).

## Decision

Add `EMBEDDING_PROVIDER=fastembed`, keeping pgvector:

- Model: `BAAI/bge-small-en-v1.5` through [fastembed](https://github.com/qdrant/fastembed) (ONNX, CPU only). 384
  dimensions (fastembed serves a quantized ONNX build), free, no API key, no per-call cost, and no network after the image is built (models are
  downloaded in the Dockerfile).
- Storage: a second nullable column `embedding_dense vector(384)` (migration 017). The 128-dimension hashed column is
  unchanged and stays the default (`EMBEDDING_PROVIDER=hashed`), so existing behaviour and tests do not change.
- Relevance: dense cosine similarity is high even for unrelated text, so results below `DENSE_MIN_SIMILARITY`
  (0.52) are dropped. Calibrated on this corpus: off-topic queries topped out at 0.517, every benchmark query
  scored at least 0.535. That margin is thin; a larger corpus needs recalibration.
- Optional reranker: `RERANKER_MODEL=Xenova/ms-marco-MiniLM-L-6-v2` (cross-encoder) reorders the candidates hybrid
  search already judged relevant. It never adds candidates.
- Keyword scoring now ignores stop words and question words, for every provider.

Why this model: smallest well-known retrieval embedding that runs on a small CPU container (the demo target) without
PyTorch. Alternatives: a hosted embedding API (adds a key, cost and a network dependency to every request), or
`all-MiniLM-L6-v2` through sentence-transformers (similar quality, but pulls in PyTorch and a much larger image).

## Results (22 labelled queries, 7 documents; details in evaluation.md)

| Retrieval | hit@1 | hit@3 | MRR | off-topic returns nothing |
|---|---:|---:|---:|---:|
| Hashed hybrid (default) | 0.688 | 0.812 | 0.750 | 0/6 |
| Dense hybrid | 0.938 | 1.000 | 0.969 | 6/6 |
| Dense vectors only | 1.000 | 1.000 | 1.000 | 6/6 |
| Dense hybrid + reranker | 0.938 | 1.000 | 0.958 | 6/6 |

- Dense embeddings help retrieval on paraphrased queries.
- **The reranker did not help**: on 7 documents and 3 results the candidate order is already right, and it adds a
  second model (extra latency and memory). It stays available behind its switch but is not recommended.
- Vectors-only beat hybrid on this set; the keyword channel adds little once embeddings handle paraphrase. Hybrid
  stays the default because exact identifiers (`PAY-442`, `DB_TIMEOUT`) are an operations requirement and this query set
  has only a few of them.

## Limits

- Tiny corpus and a developer-written query set: this shows relative differences, not general retrieval quality.
- The effect on OpsBench diagnosis scores is not established; the end-to-end comparison needs live runs
  (see evaluation.md). RAG was worth 25 diagnosis points in the original ablation (69% to 44% without it), but that
  is a different question from hashed vs dense.
- Neural embeddings are not bit-for-bit reproducible across onnxruntime versions; tests use a fake embedder.

## Consequences

- The image grows by roughly 250 MB (onnxruntime 78 MB, models 151 MB, dependencies); the final image is 960 MB. This applies even when the option is off.
- Switching providers requires re-ingesting knowledge; startup ingestion already does that on every start.

## Result: end-to-end effect on the agent (added after the live runs)

Model mode, same code, only `EMBEDDING_PROVIDER` changed (`backend/benchmarks/opsbench/v2/results/e_*`,
`heldout/results/h_dense_model_*`):

| Set | Embeddings | Task success | Diagnosis |
|---|---|---:|---:|
| v2 (100) | hashed, 1 run | 88% | 86% |
| v2 (100) | neural, 2 runs | 88% / 84% | 87% / 85% |
| held-out (28) | hashed, 2 runs | 82% / 86% | 86% / 79% |
| held-out (28) | neural, 2 runs | 82% / 79% | 82% / 86% |

No measurable benefit: every difference is inside run-to-run noise, and the neural runs are not better on any
metric. The retrieval gain on the labelled query set (hit@1 0.69 to 0.94) is real, but the corpus is seven documents
and the agent already finds the right runbook with hashed vectors on these scenarios. The decision stands: keep the
option, leave it off by default, since it adds about 150 MB of model files and 78 MB of runtime to the image for no
measured outcome gain. It becomes worth enabling if the knowledge base grows and paraphrased queries matter.
