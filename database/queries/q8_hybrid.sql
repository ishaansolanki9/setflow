WITH filters AS NOT MATERIALIZED (
    SELECT
        %(anchor_id)s::bigint AS anchor_id,
        %(set_id)s::bigint AS set_id,
        %(genre_id)s::integer AS genre_id,
        %(min_bpm)s::double precision AS min_bpm,
        %(max_bpm)s::double precision AS max_bpm,
        %(min_energy)s::double precision AS min_energy,
        %(max_energy)s::double precision AS max_energy
), anchor AS (
    SELECT feature_vector
    FROM public.audio_feature
    WHERE track_id = %(anchor_id)s::bigint AND feature_vector IS NOT NULL
), recent_sets AS (
    SELECT set_id
    FROM public.dj_set
    WHERE %(exclude_recent)s::boolean
      AND status = 'COMPLETED' AND performed_at <= %(as_of)s::timestamptz
    ORDER BY performed_at DESC, set_id DESC
    LIMIT 3
), eligible AS MATERIALIZED (
    -- Evaluate distance over the full filtered pool for exact hybrid results.
    SELECT f.track_id, f.feature_vector <=> anchor.feature_vector AS distance
    FROM public.audio_feature AS f
    CROSS JOIN filters
    CROSS JOIN anchor
    WHERE f.feature_vector IS NOT NULL AND f.track_id <> filters.anchor_id
      AND (filters.min_bpm IS NULL OR f.tempo_bpm >= filters.min_bpm)
      AND (filters.max_bpm IS NULL OR f.tempo_bpm <= filters.max_bpm)
      AND (filters.min_energy IS NULL OR f.energy >= filters.min_energy)
      AND (filters.max_energy IS NULL OR f.energy <= filters.max_energy)
      AND (filters.genre_id IS NULL OR EXISTS (
          SELECT 1 FROM public.track_genre AS tg
          WHERE tg.track_id = f.track_id AND tg.genre_id = filters.genre_id
      ))
      AND NOT EXISTS (
          SELECT 1 FROM public.set_track AS entry
          WHERE entry.set_id = filters.set_id AND entry.track_id = f.track_id
      )
      AND NOT EXISTS (
          SELECT 1
          FROM recent_sets AS recent
          JOIN public.set_track AS entry ON entry.set_id = recent.set_id
          WHERE entry.track_id = f.track_id
      )
), best AS (
    SELECT track_id, distance
    FROM eligible
    ORDER BY distance, track_id
    LIMIT %(limit)s::integer
)
SELECT catalog.*, best.distance
FROM best
JOIN public.track_catalog AS catalog USING (track_id)
ORDER BY best.distance, best.track_id;
