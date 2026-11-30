# SetFlow measurements

Run on PostgreSQL 16.13 and pgvector 0.8.7 with 14,128 catalog tracks, including 13,128 audio vectors. Every timed case had five warmups and 30 measured reads. Times below are median client milliseconds. Each experiment adds one index at a time and validates that ordinary B-tree indexing preserves ordered result IDs.

## Library search

| Genre | Eligible tracks | Baseline | Genre-first B-tree | Baseline → indexed shared buffer hits |
| --- | ---: | ---: | ---: | ---: |
| House | 25 | 3.844 | 2.640 | 7,833 → 4,842 |
| Electronic | 616 | 4.296 | 3.894 | 7,933 → 7,933 |

Both requests used 115–135 BPM and minimum energy 0.55. The 992 KiB `track_genre(genre_id, track_id)` index gave the selective House query an index-only path to 97 genre entries. The PostgreSQL plan for Electronic kept the same total shared hits as its baseline. [Main results](results/main/summary.json) · [House baseline plan](results/main/baseline-house.plan.json) · [House indexed plan](results/main/genre_index-house.plan.json)

A separate benchmark compared a leading BPM index with a composite BPM and energy index. For House, the baseline, BPM, and composite medians were 3.582, 3.196, and 2.877 ms. For Electronic they were 4.052, 1.264, and 1.242 ms. The indexes used 304 KiB and 424 KiB respectively. The single-column index got most of the broad-case benefit and costs less space. [BPM index results](results/bpm/summary.json)

## History scaling

| Completed sets | Set entries | Recent exclusion baseline → partial B-tree | Never played baseline → track-first B-tree |
| ---: | ---: | ---: | ---: |
| 1,000 | 9,975 | 2.591 → 2.549 | 2.676 → 1.074 |
| 5,000 | 49,947 | 3.348 → 2.423 | 13.114 → 1.113 |
| 10,000 | 99,975 | 3.734 → 2.170 | 18.498 → 1.218 |

The partial completed-set index serves the timestamp-ordered top-three lookup. The track-first membership index serves the opposite lookup direction from the set-first key. At 10,000 sets it changes the never-played plan from a right hash anti-join to a merge anti-join with ordered input from the index. The indexed plan processes 240 set entries before reaching the result limit. [1,000 sets](results/history-1000/summary.json) · [5,000 sets](results/history-5000/summary.json) · [10,000 sets](results/history-10000/summary.json)

## Candidate retrieval

Structured and Hybrid met all request filters on all returned tracks for the three saved requests. Pure Similarity met 0%, 30%, and 0% for the narrow, broad, and recency cases. The three modes returned ten candidates per case. Hybrid uses the hard request constraints and cosine distance to rank the survivors. [Saved requests and candidate IDs](results/main/summary.json)

HNSW used its cosine index at the default `ef_search = 40`. Across the three pure similarity anchors, exact median latency ranged from 1.855 to 1.925 ms and HNSW median latency from 0.115 to 0.121 ms. It recovered all ten exact neighbors for each tested anchor. The index occupied about 4.2 MiB. The three-anchor study measures overlap with the exact feature-distance ranking. The workload and ratings are simulated, and these results cannot establish track suitability for a live audience. [Vector measurements](results/main/summary.json)
