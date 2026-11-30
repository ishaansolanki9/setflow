SELECT
    entry.position,
    t.track_id,
    t.title,
    a.artist_name,
    f.tempo_bpm,
    f.energy
FROM public.set_track AS entry
JOIN public.track AS t ON t.track_id = entry.track_id
JOIN public.artist AS a ON a.artist_id = t.artist_id
LEFT JOIN public.audio_feature AS f ON f.track_id = t.track_id
WHERE entry.set_id = %(set_id)s::bigint
ORDER BY entry.position;
