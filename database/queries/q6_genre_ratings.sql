SELECT
    from_genre.genre_name AS from_genre,
    to_genre.genre_name AS to_genre,
    count(adjacent.rating) AS rating_count,
    avg(adjacent.rating)::double precision AS average_rating
FROM public.completed_adjacent_tracks AS adjacent
JOIN public.track_genre AS from_tag ON from_tag.track_id = adjacent.from_track_id AND from_tag.is_direct
JOIN public.genre AS from_genre ON from_genre.genre_id = from_tag.genre_id
JOIN public.track_genre AS to_tag ON to_tag.track_id = adjacent.to_track_id AND to_tag.is_direct
JOIN public.genre AS to_genre ON to_genre.genre_id = to_tag.genre_id
GROUP BY from_genre.genre_id, to_genre.genre_id
HAVING count(adjacent.rating) >= %(min_ratings)s::integer
ORDER BY average_rating DESC NULLS LAST, rating_count DESC, from_genre.genre_name, to_genre.genre_name
LIMIT %(limit)s::integer;
