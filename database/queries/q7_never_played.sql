SELECT catalog.*
FROM public.track_catalog AS catalog
WHERE NOT EXISTS (
    SELECT 1
    FROM public.set_track AS entry
    JOIN public.dj_set AS s ON s.set_id = entry.set_id
    WHERE entry.track_id = catalog.track_id AND s.status = 'COMPLETED'
)
ORDER BY catalog.track_id
LIMIT %(limit)s::integer;
