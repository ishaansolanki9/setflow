SELECT
    outgoing.track_id AS from_track_id,
    outgoing.title AS from_title,
    incoming.track_id AS to_track_id,
    incoming.title AS to_title,
    count(*) AS transition_count
FROM public.completed_adjacent_tracks AS adjacent
JOIN public.track AS outgoing ON outgoing.track_id = adjacent.from_track_id
JOIN public.track AS incoming ON incoming.track_id = adjacent.to_track_id
GROUP BY outgoing.track_id, outgoing.title, incoming.track_id, incoming.title
ORDER BY transition_count DESC, from_track_id, to_track_id
LIMIT %(limit)s::integer;
