WITH filters AS NOT MATERIALIZED (
    SELECT
        nullif(btrim(%(title)s::text), '') AS title,
        nullif(btrim(%(artist)s::text), '') AS artist,
        %(genre_id)s::integer AS genre_id,
        %(min_bpm)s::double precision AS min_bpm,
        %(max_bpm)s::double precision AS max_bpm,
        %(min_energy)s::double precision AS min_energy,
        %(max_energy)s::double precision AS max_energy
)
SELECT catalog.*
FROM public.track_catalog AS catalog
CROSS JOIN filters
WHERE (filters.title IS NULL OR strpos(lower(catalog.title), lower(filters.title)) > 0)
  AND (filters.artist IS NULL OR strpos(lower(catalog.artist_name), lower(filters.artist)) > 0)
  AND (filters.min_bpm IS NULL OR catalog.tempo_bpm >= filters.min_bpm)
  AND (filters.max_bpm IS NULL OR catalog.tempo_bpm <= filters.max_bpm)
  AND (filters.min_energy IS NULL OR catalog.energy >= filters.min_energy)
  AND (filters.max_energy IS NULL OR catalog.energy <= filters.max_energy)
  AND (filters.genre_id IS NULL OR EXISTS (
      SELECT 1 FROM public.track_genre AS tg
      WHERE tg.track_id = catalog.track_id AND tg.genre_id = filters.genre_id
  ))
ORDER BY catalog.tempo_bpm NULLS LAST, catalog.track_id
LIMIT %(limit)s::integer;
