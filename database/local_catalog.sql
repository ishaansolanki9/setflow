CREATE TABLE IF NOT EXISTS public.local_recording (
    track_id bigint PRIMARY KEY REFERENCES public.track (track_id),
    album text NOT NULL,
    title_search text NOT NULL,
    artist_search text NOT NULL,
    album_search text GENERATED ALWAYS AS (public.setflow_search_text(album)) STORED,
    search_document tsvector GENERATED ALWAYS AS (
        to_tsvector('simple', title_search || ' ' || artist_search)
    ) STORED,
    popularity smallint CHECK (popularity BETWEEN 0 AND 100),
    source_name text NOT NULL
);

CREATE INDEX IF NOT EXISTS local_title_idx ON public.local_recording USING gin (title_search gin_trgm_ops);
CREATE INDEX IF NOT EXISTS local_artist_idx ON public.local_recording USING gin (artist_search gin_trgm_ops);
CREATE INDEX IF NOT EXISTS local_album_idx ON public.local_recording USING gin (album_search gin_trgm_ops);
CREATE INDEX IF NOT EXISTS local_title_artist_idx ON public.local_recording USING gin (search_document);

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'setflow_app') THEN
        GRANT SELECT ON public.local_recording TO setflow_app;
    END IF;
END;
$$;
