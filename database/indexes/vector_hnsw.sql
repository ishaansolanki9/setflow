CREATE INDEX idx_audio_feature_hnsw_cosine ON public.audio_feature
USING hnsw (feature_vector vector_cosine_ops);
