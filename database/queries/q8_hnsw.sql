SELECT f.track_id, f.feature_vector <=> %(anchor_vector)s::vector(8) AS distance
FROM public.audio_feature AS f
WHERE f.feature_vector IS NOT NULL AND f.track_id <> %(anchor_id)s::bigint
  AND NOT EXISTS (
      SELECT 1 FROM public.set_track AS entry
      WHERE entry.set_id = %(set_id)s::bigint AND entry.track_id = f.track_id
  )
ORDER BY f.feature_vector <=> %(anchor_vector)s::vector(8)
LIMIT %(limit)s::integer;
