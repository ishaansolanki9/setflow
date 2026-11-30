WITH anchor AS (
    SELECT feature_vector
    FROM public.audio_feature
    WHERE track_id = %(anchor_id)s::bigint AND feature_vector IS NOT NULL
), eligible AS MATERIALIZED (
    -- Compute every eligible distance before sorting, even if an HNSW index exists.
    SELECT f.track_id, f.feature_vector <=> anchor.feature_vector AS distance
    FROM public.audio_feature AS f
    CROSS JOIN anchor
    WHERE f.feature_vector IS NOT NULL AND f.track_id <> %(anchor_id)s::bigint
      AND NOT EXISTS (
          SELECT 1 FROM public.set_track AS entry
          WHERE entry.set_id = %(set_id)s::bigint AND entry.track_id = f.track_id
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
