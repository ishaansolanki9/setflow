SELECT
    t.track_id,
    t.title,
    a.artist_name,
    count(*) AS play_count
FROM public.dj_set AS s
JOIN public.set_track AS entry ON entry.set_id = s.set_id
JOIN public.track AS t ON t.track_id = entry.track_id
JOIN public.artist AS a ON a.artist_id = t.artist_id
WHERE s.status = 'COMPLETED'
GROUP BY t.track_id, t.title, a.artist_name
ORDER BY play_count DESC, t.track_id
LIMIT %(limit)s::integer;
