-- Optional neural embeddings (EMBEDDING_PROVIDER=fastembed, BAAI/bge-small-en-v1.5, 384 dimensions).
-- The hashed 128-dimension column stays the default; this column is filled only when a dense provider is on.
ALTER TABLE knowledge_chunks ADD COLUMN IF NOT EXISTS embedding_dense vector(384);
