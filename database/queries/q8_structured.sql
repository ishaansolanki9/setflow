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
    SELECT f.tempo_bpm, f.energy
    FROM filters
    JOIN public.track AS t ON t.track_id = filters.anchor_id
    LEFT JOIN public.audio_feature AS f ON f.track_id = t.track_id
), recent_sets AS (
    SELECT set_id
    FROM public.dj_set
    WHERE %(exclude_recent)s::boolean
      AND status = 'COMPLETED' AND performed_at <= %(as_of)s::timestamptz
    ORDER BY performed_at DESC, set_id DESC
    LIMIT 3
)
SELECT
    catalog.*,
    abs(catalog.tempo_bpm - anchor.tempo_bpm) AS bpm_gap,
    abs(catalog.energy - anchor.energy) AS energy_gap
FROM public.track_catalog AS catalog
CROSS JOIN filters
CROSS JOIN anchor
WHERE catalog.track_id <> filters.anchor_id
  AND (anchor.tempo_bpm IS NOT NULL OR (filters.min_bpm IS NOT NULL AND filters.max_bpm IS NOT NULL))
  AND (filters.min_bpm IS NULL OR catalog.tempo_bpm >= filters.min_bpm)
  AND (filters.max_bpm IS NULL OR catalog.tempo_bpm <= filters.max_bpm)
  AND (filters.min_energy IS NULL OR catalog.energy >= filters.min_energy)
  AND (filters.max_energy IS NULL OR catalog.energy <= filters.max_energy)
  AND (filters.genre_id IS NULL OR EXISTS (
      SELECT 1 FROM public.track_genre AS tg
      WHERE tg.track_id = catalog.track_id AND tg.genre_id = filters.genre_id
  ))
  AND NOT EXISTS (
      SELECT 1 FROM public.set_track AS entry
      WHERE entry.set_id = filters.set_id AND entry.track_id = catalog.track_id
  )
  AND NOT EXISTS (
      SELECT 1
      FROM recent_sets AS recent
      JOIN public.set_track AS entry ON entry.set_id = recent.set_id
      WHERE entry.track_id = catalog.track_id
  )
ORDER BY
    bpm_gap NULLS LAST,
    CASE WHEN anchor.tempo_bpm IS NULL THEN catalog.tempo_bpm END NULLS LAST,
    CASE WHEN anchor.tempo_bpm IS NOT NULL THEN abs(catalog.energy - anchor.energy) END NULLS LAST,
    catalog.track_id
LIMIT %(limit)s::integer;
