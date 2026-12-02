-- DJ profile only. Preserve catalog IDs and set history when upgrading.
ALTER TABLE public.dj_track_source
    ADD COLUMN IF NOT EXISTS catalog_kind text NOT NULL DEFAULT 'curated',
    ADD COLUMN IF NOT EXISTS external_id text,
    ADD COLUMN IF NOT EXISTS tempo_entered boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS intensity_rating smallint CHECK (intensity_rating BETWEEN 1 AND 5);

ALTER TABLE public.dj_track_source DROP CONSTRAINT IF EXISTS dj_track_source_check;
ALTER TABLE public.dj_track_source DROP CONSTRAINT IF EXISTS reference_tempo;
ALTER TABLE public.dj_track_source ADD CONSTRAINT reference_tempo CHECK (
    (listed_bpm IS NULL AND tempo_url IS NULL AND NOT tempo_entered)
    OR (listed_bpm IS NOT NULL AND (tempo_url IS NOT NULL OR tempo_entered))
);

ALTER TABLE public.audio_feature DROP CONSTRAINT IF EXISTS mix_vector_nonzero;
ALTER TABLE public.audio_feature ADD CONSTRAINT mix_vector_nonzero
    CHECK (feature_vector IS NULL OR vector_norm(feature_vector) > 0);
ALTER TABLE public.track ALTER COLUMN duration_seconds DROP NOT NULL;

CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS unaccent;

CREATE OR REPLACE FUNCTION public.setflow_search_text(value text) RETURNS text
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT btrim(regexp_replace(
        lower(public.unaccent('public.unaccent', translate(value, '''’‘ʼ', ''))),
        '[[:space:][:punct:]–—…•·‐‑“”]+', ' ', 'g'
    ));
$$;

CREATE INDEX IF NOT EXISTS studio_track_title_idx ON public.track USING gin (title gin_trgm_ops);
CREATE INDEX IF NOT EXISTS studio_artist_name_idx ON public.artist USING gin (artist_name gin_trgm_ops);
CREATE INDEX IF NOT EXISTS studio_title_search_idx ON public.track
    USING gin (public.setflow_search_text(title) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS studio_artist_search_idx ON public.artist
    USING gin (public.setflow_search_text(artist_name) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS studio_genre_track_idx ON public.track_genre (genre_id, track_id);
CREATE INDEX IF NOT EXISTS studio_bpm_idx ON public.audio_feature (tempo_bpm) WHERE tempo_bpm IS NOT NULL;
CREATE INDEX IF NOT EXISTS studio_kind_track_idx ON public.dj_track_source (catalog_kind, track_id);
CREATE UNIQUE INDEX IF NOT EXISTS studio_external_id_idx ON public.dj_track_source (catalog_kind, external_id);
CREATE SEQUENCE IF NOT EXISTS public.musicbrainz_source_ids AS bigint START WITH 2000000000;

CREATE OR REPLACE FUNCTION public.save_musicbrainz_recording(
    p_id uuid, p_title text, p_artist text, p_duration integer, p_bpm double precision, p_key text
) RETURNS bigint
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    wanted_track bigint;
    wanted_artist bigint;
BEGIN
    IF p_id IS NULL OR nullif(btrim(p_title), '') IS NULL OR nullif(btrim(p_artist), '') IS NULL
       OR length(p_title) > 1000 OR length(p_artist) > 1000
       OR (p_duration IS NOT NULL AND p_duration < 1)
       OR (p_bpm IS NOT NULL AND NOT p_bpm BETWEEN 40 AND 250)
       OR length(p_key) > 40 THEN
        RAISE EXCEPTION 'Invalid recording metadata.' USING ERRCODE = '22023';
    END IF;

    PERFORM pg_advisory_xact_lock(hashtextextended(p_id::text, 11011));
    SELECT track_id INTO wanted_track FROM public.dj_track_source
    WHERE catalog_kind = 'musicbrainz' AND external_id = p_id::text;

    IF NOT FOUND THEN
        PERFORM pg_advisory_xact_lock(hashtextextended(lower(btrim(p_artist)), 22112));
        SELECT artist_id INTO wanted_artist FROM public.artist
        WHERE artist_name = btrim(p_artist) ORDER BY artist_id LIMIT 1;
        IF NOT FOUND THEN
            INSERT INTO public.artist (artist_id, artist_name)
            VALUES (nextval('public.musicbrainz_source_ids'), btrim(p_artist)) RETURNING artist_id INTO wanted_artist;
        END IF;
        INSERT INTO public.track (source_track_id, artist_id, title, duration_seconds)
        VALUES (nextval('public.musicbrainz_source_ids'), wanted_artist, btrim(p_title), p_duration)
        RETURNING track_id INTO wanted_track;
        INSERT INTO public.dj_track_source (track_id, source_url, catalog_kind, external_id)
        VALUES (wanted_track, 'https://musicbrainz.org/recording/' || p_id::text, 'musicbrainz', p_id::text);
    END IF;

    IF p_bpm IS NOT NULL THEN
        INSERT INTO public.audio_feature (track_id, tempo_bpm) VALUES (wanted_track, p_bpm)
        ON CONFLICT (track_id) DO UPDATE SET tempo_bpm = excluded.tempo_bpm;
        UPDATE public.dj_track_source SET listed_bpm = p_bpm, tempo_entered = true
        WHERE track_id = wanted_track;
    END IF;
    IF nullif(btrim(p_key), '') IS NOT NULL THEN
        UPDATE public.dj_track_source SET musical_key = btrim(p_key) WHERE track_id = wanted_track;
    END IF;
    RETURN wanted_track;
END;
$$;

REVOKE EXECUTE ON FUNCTION public.save_musicbrainz_recording(uuid, text, text, integer, double precision, text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION public.set_track_intensity(p_track_id bigint, p_rating smallint) RETURNS boolean
LANGUAGE sql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    WITH updated AS (
        UPDATE public.dj_track_source SET intensity_rating = p_rating
        WHERE track_id = p_track_id RETURNING track_id
    )
    SELECT EXISTS (SELECT 1 FROM updated);
$$;

REVOKE EXECUTE ON FUNCTION public.set_track_intensity(bigint, smallint) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'setflow_app') THEN
        GRANT EXECUTE ON FUNCTION public.save_musicbrainz_recording(uuid, text, text, integer, double precision, text) TO setflow_app;
        GRANT EXECUTE ON FUNCTION public.set_track_intensity(bigint, smallint) TO setflow_app;
    END IF;
END;
$$;
