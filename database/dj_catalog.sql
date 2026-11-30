-- Apply only to the curated DJ catalog. Its vectors represent catalog metadata.
ALTER TABLE public.audio_feature
    DROP CONSTRAINT vector_requires_complete_features,
    ADD CONSTRAINT mix_vector_nonzero CHECK (feature_vector IS NOT NULL AND vector_norm(feature_vector) > 0);

CREATE TABLE public.dj_track_source (
    track_id bigint PRIMARY KEY REFERENCES public.track (track_id),
    source_url text NOT NULL CHECK (source_url LIKE 'https://%'),
    selection_url text CHECK (selection_url LIKE 'https://%'),
    tempo_url text CHECK (tempo_url LIKE 'https://%'),
    listed_bpm double precision CHECK (listed_bpm BETWEEN 40 AND 250),
    musical_key text,
    CHECK ((listed_bpm IS NULL) = (tempo_url IS NULL))
);

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'setflow_app') THEN
        GRANT SELECT ON public.dj_track_source TO setflow_app;
    END IF;
END;
$$;
