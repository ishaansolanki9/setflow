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

## Run the DJ catalog

Initialize and load the `dj` profile once. The final command reopens the app with that catalog.

```sh
python -m scripts.local_db init dj
python -m scripts.local_db run dj -- python -m scripts.expand_catalog
python -m scripts.local_db run dj -- python -m streamlit run app/main.py --server.address 127.0.0.1
```

The catalog loads 115 DJ picks and the verified Free Music Archive metadata. Use `--curated-only` with `scripts.expand_catalog` to skip the archive download. Running the expansion again can add new picks to an existing `dj` profile while retaining track IDs and set history. The seed includes one draft, **Club Warmup**. The Library displays up to 200 results per page and searches the full local catalog by title, artist, genre, or tempo.

The [catalog CSV](catalog/dj_tracks.csv) covers pop, hyperpop, rap, house, techno, drum & bass, EDM, trance, melodic house and techno, and dubstep. It contains version-specific metadata and links compiled on November 30, 2026. Track selections combine chart entries, established DJ tracks, and hyperpop scene picks. [Beatport Mainstage](https://www.beatport.com/genre/mainstage/96/top-100) · [Beatport Trance](https://www.beatport.com/genre/trance-main-floor/7/top-100) · [Beatport Dubstep](https://www.beatport.com/genre/dubstep/18/top-100) · [Beatport Melodic House & Techno](https://www.beatport.com/genre/melodic-house-and-techno/90/top-100) · [Billboard Hot 100](https://ca.billboard.com/charts/hot-100/2026-11-28) · [100 gecs on SoundCloud](https://soundcloud.com/100gecs/sets/1000-gecs)

Use **Online lookup** when a recording is missing locally. Search MusicBrainz by title and artist, select the version, and save it in the library. Use optional BPM and musical key fields for measurements you know. The app records those BPM values as user-entered. [MusicBrainz recording search](https://musicbrainz.org/doc/MusicBrainz_API/Search)

### Mix and plan a route

1. In **Next Track**, select an anchor. Mix fit weights tempo at 76%, harmonic key at 20%, and a shared genre at 4%. A match can use half-time or double-time tempo. Use **Cross-genre only** to show a different primary genre, or switch from DJ picks to the full tempo-ready catalog.
2. Open **Transition Route** or choose **Plan route from this track** in Next Track. Pick a destination and set 1–12 transitions. Three transitions means start, two bridge tracks, and destination. Plan a route from Flo Rida’s “Low” to “Baddadan” to see how the results can cross genres. Scores and reasons are shown for each handoff.
3. Choose a route. **Append route to draft** adds it in order when the start matches the draft’s last track or the draft is empty. Use Set Builder to review and complete that sequence.

The route planner uses a bounded search over distinct bridge tracks with BPM to find up to three alternatives. It favors strong individual transitions and spreads larger tempo changes across the route. The app identifies weak transitions and missing measurements. Drum & bass picks listed from 80 to below 96 BPM use double that value for mixing, and the database keeps the listed BPM. The benchmark profile uses its original audio-feature vectors. [Harmonic mixing guide](https://mixedinkey.com/integration/harmonic-mixing-101/)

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
