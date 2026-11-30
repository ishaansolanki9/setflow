CREATE FUNCTION public.guard_set_lifecycle()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    track_count bigint;
    first_position integer;
    last_position integer;
    transition_count bigint;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status IS DISTINCT FROM 'DRAFT' THEN
            RAISE EXCEPTION 'A set must start as a draft.' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;

    IF OLD.status = 'COMPLETED' THEN
        RAISE EXCEPTION 'Completed sets are read-only.' USING ERRCODE = '55000';
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    IF NEW.set_id IS DISTINCT FROM OLD.set_id THEN
        RAISE EXCEPTION 'A set ID cannot be changed.' USING ERRCODE = '23514';
    END IF;

    IF NEW.status = 'COMPLETED' THEN
        SELECT count(*), min(position), max(position)
        INTO track_count, first_position, last_position
        FROM public.set_track WHERE set_id = OLD.set_id;

        IF track_count < 2 OR first_position <> 1 OR last_position <> track_count THEN
            RAISE EXCEPTION 'Completing a set requires at least two tracks at consecutive positions starting with 1.'
                USING ERRCODE = '23514';
        END IF;

        SELECT count(*) INTO transition_count FROM public.transition WHERE set_id = OLD.set_id;
        IF transition_count <> track_count - 1 THEN
            RAISE EXCEPTION 'Completing a set requires one transition for each adjacent track pair.'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE FUNCTION public.lock_draft(p_set_id bigint)
RETURNS void
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    set_status text;
BEGIN
    SELECT status INTO set_status
    FROM public.dj_set WHERE set_id = p_set_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Set % does not exist.', p_set_id USING ERRCODE = '23503';
    END IF;
    IF set_status <> 'DRAFT' THEN
        RAISE EXCEPTION 'Completed sets are read-only.' USING ERRCODE = '55000';
    END IF;
END;
$$;

CREATE FUNCTION public.guard_draft_child()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM public.lock_draft(OLD.set_id);
        RETURN OLD;
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.set_id IS DISTINCT FROM OLD.set_id THEN
        RAISE EXCEPTION 'A row cannot be moved to another set.' USING ERRCODE = '23514';
    END IF;
    PERFORM public.lock_draft(NEW.set_id);
    RETURN NEW;
END;
$$;

CREATE TRIGGER protect_set_lifecycle
BEFORE INSERT OR UPDATE OR DELETE ON public.dj_set
FOR EACH ROW EXECUTE FUNCTION public.guard_set_lifecycle();

CREATE TRIGGER protect_set_tracks
BEFORE INSERT OR UPDATE OR DELETE ON public.set_track
FOR EACH ROW EXECUTE FUNCTION public.guard_draft_child();

CREATE TRIGGER protect_transitions
BEFORE INSERT OR UPDATE OR DELETE ON public.transition
FOR EACH ROW EXECUTE FUNCTION public.guard_draft_child();

CREATE FUNCTION public.create_draft(p_set_name text, p_venue text DEFAULT NULL)
RETURNS bigint
LANGUAGE sql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    INSERT INTO public.dj_set (set_name, venue)
    VALUES (btrim(p_set_name), nullif(btrim(p_venue), ''))
    RETURNING set_id;
$$;

CREATE FUNCTION public.replace_draft_tracks(
    p_set_id bigint,
    p_expected_track_ids bigint[],
    p_track_ids bigint[]
)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    current_track_ids bigint[];
BEGIN
    PERFORM public.lock_draft(p_set_id);

    IF p_expected_track_ids IS NULL OR p_track_ids IS NULL
       OR array_ndims(p_expected_track_ids) > 1 OR array_ndims(p_track_ids) > 1 THEN
        RAISE EXCEPTION 'Draft orders must be one-dimensional track ID lists.' USING ERRCODE = '22023';
    END IF;

    SELECT coalesce(array_agg(track_id ORDER BY position), ARRAY[]::bigint[])
    INTO current_track_ids
    FROM public.set_track WHERE set_id = p_set_id;

    IF current_track_ids IS DISTINCT FROM p_expected_track_ids THEN
        RAISE EXCEPTION 'The draft changed since it was opened. Reload the draft and try again.'
            USING ERRCODE = '40001';
    END IF;

    IF current_track_ids IS NOT DISTINCT FROM p_track_ids THEN
        RETURN;
    END IF;

    DELETE FROM public.transition WHERE set_id = p_set_id;
    DELETE FROM public.set_track WHERE set_id = p_set_id;

    INSERT INTO public.set_track (set_id, position, track_id)
    SELECT p_set_id, requested.position, requested.track_id
    FROM unnest(p_track_ids) WITH ORDINALITY AS requested(track_id, position);
END;
$$;

CREATE FUNCTION public.finalize_set(
    p_set_id bigint,
    p_performed_at timestamptz,
    p_ratings smallint[] DEFAULT NULL
)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    track_count bigint;
    first_position integer;
    last_position integer;
BEGIN
    PERFORM public.lock_draft(p_set_id);

    IF p_performed_at IS NULL OR NOT isfinite(p_performed_at) THEN
        RAISE EXCEPTION 'A completed set needs a finite performance timestamp.' USING ERRCODE = '22023';
    END IF;

    SELECT count(*), min(position), max(position)
    INTO track_count, first_position, last_position
    FROM public.set_track WHERE set_id = p_set_id;

    IF track_count < 2 OR first_position <> 1 OR last_position <> track_count THEN
        RAISE EXCEPTION 'Completing a set requires at least two tracks at consecutive positions starting with 1.'
            USING ERRCODE = '23514';
    END IF;
    IF p_ratings IS NOT NULL AND (array_ndims(p_ratings) <> 1 OR cardinality(p_ratings) <> track_count - 1) THEN
        RAISE EXCEPTION 'Provide one rating or NULL for each transition.' USING ERRCODE = '22023';
    END IF;

    INSERT INTO public.transition AS existing (set_id, from_position, rating)
    SELECT p_set_id, position, p_ratings[array_lower(p_ratings, 1) + position - 1]
    FROM public.set_track WHERE set_id = p_set_id AND position < track_count
    ON CONFLICT (set_id, from_position) DO UPDATE SET rating = excluded.rating
    WHERE p_ratings IS NOT NULL AND existing.rating IS DISTINCT FROM excluded.rating;

    UPDATE public.dj_set SET status = 'COMPLETED', performed_at = p_performed_at
    WHERE set_id = p_set_id;
END;
$$;

REVOKE EXECUTE ON FUNCTION public.guard_set_lifecycle(), public.guard_draft_child(), public.lock_draft(bigint)
    FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION public.create_draft(text, text), public.replace_draft_tracks(bigint, bigint[], bigint[]),
    public.finalize_set(bigint, timestamptz, smallint[]) FROM PUBLIC;
