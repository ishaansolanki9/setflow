CREATE VIEW public.track_catalog AS
SELECT
    t.track_id,
    t.source_track_id,
    t.title,
    a.artist_name,
    ARRAY(
        SELECT g.genre_name
        FROM public.track_genre AS tg
        JOIN public.genre AS g ON g.genre_id = tg.genre_id
        WHERE tg.track_id = t.track_id
        ORDER BY tg.is_direct DESC, g.genre_name, g.genre_id
    ) AS genres,
    f.tempo_bpm,
    f.energy
FROM public.track AS t
JOIN public.artist AS a ON a.artist_id = t.artist_id
LEFT JOIN public.audio_feature AS f ON f.track_id = t.track_id;

CREATE VIEW public.completed_adjacent_tracks AS
SELECT
    s.set_id,
    s.performed_at,
    tr.from_position,
    tr.to_position,
    outgoing.track_id AS from_track_id,
    incoming.track_id AS to_track_id,
    tr.rating,
    tr.transition_type,
    tr.notes
FROM public.transition AS tr
JOIN public.dj_set AS s ON s.set_id = tr.set_id
JOIN public.set_track AS outgoing ON (outgoing.set_id, outgoing.position) = (tr.set_id, tr.from_position)
JOIN public.set_track AS incoming ON (incoming.set_id, incoming.position) = (tr.set_id, tr.to_position)
WHERE s.status = 'COMPLETED';
