# SetFlow

SetFlow is a local DJ set planner for CSDS 341. Search for recordings, compare potential mixes, plan a route between songs, assemble an ordered draft, and review completed sets. PostgreSQL handles catalog search, set transactions, and analytics. The benchmark profile compares three next-track retrieval methods.

## Local setup

Use Python 3.12, PostgreSQL 16 with its client and server tools on `PATH`, and pgvector installed for that exact PostgreSQL server. The tested server and extension versions are 16.13 and 0.8.7. For a fresh installation, follow the [pgvector installation instructions](https://github.com/pgvector/pgvector#installation). Set `PG_CONFIG` to the desired `pg_config` executable if multiple PostgreSQL versions are installed.

Create the Python environment from the SetFlow directory.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Run the DJ workspace

Build and import the local catalog once. The first build downloads about 1 GB of source data. The final command reopens your saved sets and searches the imported catalog.

```sh
python -m scripts.local_db init dj
python -m scripts.build_local_catalog
python -m scripts.local_db run dj -- python -m scripts.import_local_catalog
python -m scripts.local_db run dj -- python -m streamlit run app/main.py --server.address 127.0.0.1
```

Open **Search** and choose **Track**, **Artist**, or **Album**. Click a track directly in the results table. In Track mode you can enter a title and artist together. Use **Filter** to narrow an artist result to a title or to search for an album by a specific artist. Large results use pages of 200, with each page displayed as a full table.

The build writes `.local/tracks.csv`. Every row has a title, artist, genre, BPM, and source. The import validates the CSV, loads normalized tracks, artists, and genres in a transaction, and maintains trigram and full-text search indexes. Next Track and Transition Route use the BPM index to find candidates around relevant tempos, including half-time and double-time. Search and mixing work locally after import. The CSV, downloads, and database are ignored by Git.

Use `python -m scripts.build_local_catalog --small` for a smaller download. Use `--csv /path/to/tracks.csv` on the import command if you already have a copy. Reimporting preserves saved set references and ratings. Coverage reflects the source snapshots and artists or albums may have partial discographies.

The CSV combines metadata and measurements from Oleg Fostenko’s 2024 CC BY 4.0 release, Maharshi Pandya’s Spotify Tracks Dataset, MusicOSet by Mariana O. Silva, Laís Mota, and Mirella M. Moro, and the existing sourced DJ chart picks. The build normalizes genre names and combines rows for the same source recording. Each row includes its measurement source. [Fostenko dataset](https://zenodo.org/records/11453410) · [Spotify Tracks Dataset](https://huggingface.co/datasets/maharshipandya/spotify-tracks-dataset) · [MusicOSet and CC BY 4.0 license](https://zenodo.org/records/4904639)

### Demo with the local catalog

1. Create a draft in **Set Builder**, or choose an existing draft to add to.
2. In **Transition Route**, select each endpoint from its search results. Set **Transitions** to 3, then choose **Build route** to find bridge tracks and show each transition score.
3. Choose **Append route to draft** and return to **Set Builder** to show the saved running order with BPM and genre.

For a rehearsal, try Daft Punk’s “One More Time” as the opener and David Guetta’s “Titanium” as the destination.

### Mix and plan a route

1. In **Next Track**, select a current recording. Mix fit weights tempo at 40%, genre at 30%, and dance-floor intensity at 30%. Related styles, smaller intensity changes, and a close tempo score higher. Open **Compare two tracks** to score a specific pairing.
2. Open **Transition Route** or choose **Plan route from this track** in Next Track. Pick a destination and set 1–12 transitions. Three transitions means start, two bridge tracks, and destination. The app scores and explains each handoff.
3. Choose a route. **Append route to draft** adds it in order when the start matches the draft’s last track or the draft is empty. Use Set Builder to review and complete that sequence.

**Rate intensity** assigns a recording a level from **1 Chill** to **5 Peak-time**. You can rate a track in a comparison or on a route. Saved ratings take priority, followed by the dataset’s audio energy where available and then an estimate from genre.

#### Optional MusicBrainz and Sonovault search

Switch **Track source** to **MusicBrainz + Sonovault** in the sidebar to search online. For a database without the CSV, run `python -m scripts.local_db run dj -- python -m scripts.expand_catalog --online-only` once. Track and artist searches can check further matches on request, and album search checks a selected edition. **Save for mixes** keeps an online recording available across sessions and allows a manual BPM or key override. [MusicBrainz search and browse](https://musicbrainz.org/doc/MusicBrainz_API)

Create a free Sonovault API key, verify your email, and enter the key under **Sonovault** in the SetFlow sidebar. With the local launch command above, all browser tabs can use the connection while the server is running. A server bound to a network address keeps sidebar keys in the current session. To supply the key at launch, set `SETFLOW_SONOVAULT_API_KEY` in Streamlit’s environment. [Sonovault setup](https://sonovault.now/docs#quickstart)

Open **Next Track → Compare two tracks** to compare any two mix-ready MusicBrainz recordings. Sonovault supplies BPM and genre for scoring and musical key for display when available. [Sonovault track fields](https://sonovault.now/docs#track-by-id)

Requests send MusicBrainz recording identifiers to Sonovault. Measurements are cached in memory for up to an hour. PostgreSQL stores saved recording references, your ratings and measurements, and set order. The free plan charges a credit for each uncached recording sent in a lookup batch. [Sonovault API billing](https://sonovault.now/docs#bulk-resolve) · [Data retention terms](https://sonovault.now/terms)

The route planner searches MusicBrainz for the endpoint genres and styles that can connect them. It verifies candidates with Sonovault, skips vocal-only edits as automatic bridges, and scores eligible live results alongside previously verified and saved recordings. It gives extra weight to the weakest handoff and favors different artists when the musical fit is close. **Search more live tracks** expands the pool. [MusicBrainz recording search](https://musicbrainz.org/doc/MusicBrainz_API/Search/RecordingSearch) · [Sonovault API](https://sonovault.now/docs#bulk-resolve)

## Run the fixture

Use the small fictional catalog to test changes without downloading the FMA archive.

```sh
python -m scripts.local_db init fixture
python -m scripts.local_db run fixture -- python -m scripts.load_data --profile fixture
python -m scripts.local_db run fixture -- python -m streamlit run app/main.py --server.address 127.0.0.1
```

The local helper keeps its PostgreSQL data and log under `.local/` and disables TCP connections. It supplies the owner and app connection strings to the process it launches. `init` prepares an empty database or grants access to an existing one. The loader rejects loading over a populated catalog. Use a different profile name for a fresh copy and run `python -m scripts.local_db stop` when finished.

For an existing PostgreSQL server, apply `database/schema.sql`, `database/triggers.sql`, and `database/views.sql` in a single transaction, in that order. Create a login role for the app using the grants in `scripts/local_db.py`. Set `SETFLOW_OWNER_DSN` for setup, data, and benchmarks and `SETFLOW_DSN` for Streamlit. For a custom app role, grant `SELECT` on `dj_track_source` and `EXECUTE` on `save_musicbrainz_recording` after expansion in the DJ profile.

## Run the FMA benchmark catalog

```sh
python -m scripts.local_db init fma
python -m scripts.local_db run fma -- python -m scripts.load_data --profile fma
python -m scripts.local_db run fma -- python -m scripts.generate_sets --count 1000 --demo-draft
python -m scripts.local_db run fma -- python -m streamlit run app/main.py --server.address 127.0.0.1
```

The loader obtains the official metadata archive, verifies the publisher’s SHA-1, and reads its track, genre, and Echo Nest feature tables. It accepts `--archive /path/to/fma_metadata.zip` for an existing copy. SetFlow stores music metadata and measurements. The set history and ratings are generated, with the seed and input checksums recorded in `.local/` manifests. The fixture uses fictional tracks and sets. [Free Music Archive metadata, attribution, and CC BY 4.0 license](https://github.com/mdeff/fma)

### FMA benchmark demonstration

1. Open **Library** and show Electronic between 122 and 128 BPM with energy at least 0.70. The catalog includes subgenres in that selector.
2. Select **Warehouse Warmup** and open **Next Track**. Compare the same anchor across Structured, Similarity, and Hybrid. Set the same BPM and energy filters for the constrained modes and enable the last-three-sets exclusion.
3. Add a candidate to the draft, move it, and complete the set. Open **Analytics** to show BPM and energy at each position. Use a fresh draft for another rehearsal.
4. Show the saved before/after plans and the observed result. The smoke tests record a failed reorder and a concurrent edit rejected after finalization.

## Verify and reproduce the results

Create a disposable fixture for SQL acceptance checks. The concurrency check commits a synthetic historical set in this profile.

```sh
python -m scripts.local_db init qa
python -m scripts.local_db run qa -- python -m scripts.load_data --profile fixture --manifest .local/qa-catalog.json
python -m scripts.local_db run qa -- python -m tests.smoke
```

Use one separate FMA database for the initial index comparison, retrieval experiments, and HNSW measurements.

```sh
python -m scripts.local_db init bench
python -m scripts.local_db run bench -- python -m scripts.load_data --profile fma --manifest .local/bench-catalog.json
python -m scripts.local_db run bench -- python -m scripts.generate_sets --count 1000
python -m scripts.local_db run bench -- python -m evaluation.benchmark --suite all --output .local/results
```

The runner rolls back each optional index after measuring it. It saves raw client timings, per-query plans and buffers, result IDs, index size and build time, and summary metrics. Use `--suite history` to measure the recency and never-played queries. Repeat on fresh catalogs seeded with 1,000, 5,000, and 10,000 sets to compare scales using the same catalog and seed. Use `--suite bpm` to compare single-column and composite audio feature indexes. [Measured results and interpretation](evaluation/RESULTS.md)

The optional `library_genre.sql`, `audio_tempo.sql`, and `history_track.sql` indexes in `database/indexes/` support the library and membership queries. Apply them to the demo profile and keep the evaluation database on its baseline schema. The exact recommendation queries score the full eligible pool.

| Directory | Contents |
| --- | --- |
| `database/` | Table definitions, lifecycle triggers and routines, views, Q1–Q8 SQL, and optional index definitions |
| `app/` | Streamlit views and parameterized data access |
| `scripts/` | Local setup, archive verification, catalog import, and deterministic history |
| `catalog/` | Versioned DJ track metadata and source links |
| `evaluation/` | Benchmark runner, query plans, raw measurements, and findings |
| `tests/` | Integration checks for retrieval, permissions, constraints, rollback, and concurrent completion |
