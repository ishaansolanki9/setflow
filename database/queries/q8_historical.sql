WITH filters AS NOT MATERIALIZED (
    SELECT
        %(anchor_id)s::bigint AS anchor_id,
        %(set_id)s::bigint AS set_id,
        %(genre_id)s::integer AS genre_id,
        %(min_bpm)s::double precision AS min_bpm,
        %(max_bpm)s::double precision AS max_bpm,
        %(min_energy)s::double precision AS min_energy,
        %(max_energy)s::double precision AS max_energy,
        %(history_before)s::timestamptz AS history_before
), anchor AS (
    SELECT f.tempo_bpm
    FROM filters
    JOIN public.track AS t ON t.track_id = filters.anchor_id
    LEFT JOIN public.audio_feature AS f ON f.track_id = t.track_id
), recent_sets AS (
    SELECT s.set_id
    FROM public.dj_set AS s
    CROSS JOIN filters
    WHERE %(exclude_recent)s::boolean AND s.status = 'COMPLETED'
      AND s.performed_at <= %(as_of)s::timestamptz AND s.performed_at < filters.history_before
    ORDER BY s.performed_at DESC, s.set_id DESC
    LIMIT 3
), prior AS (
    SELECT adjacent.to_track_id, count(*) AS pair_count, avg(adjacent.rating)::double precision AS mean_rating
    FROM public.completed_adjacent_tracks AS adjacent
    CROSS JOIN filters
    WHERE adjacent.from_track_id = filters.anchor_id
      AND adjacent.performed_at <= %(as_of)s::timestamptz AND adjacent.performed_at < filters.history_before
    GROUP BY adjacent.to_track_id
)
SELECT
    catalog.*,
    coalesce(prior.pair_count, 0) AS pair_count,
    prior.mean_rating,
    abs(catalog.tempo_bpm - anchor.tempo_bpm) AS bpm_gap
FROM public.track_catalog AS catalog
CROSS JOIN filters
CROSS JOIN anchor
LEFT JOIN prior ON prior.to_track_id = catalog.track_id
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
    pair_count DESC,
    mean_rating DESC NULLS LAST,
    bpm_gap NULLS LAST,
    CASE WHEN anchor.tempo_bpm IS NULL THEN catalog.tempo_bpm END NULLS LAST,
    catalog.track_id
LIMIT %(limit)s::integer;
