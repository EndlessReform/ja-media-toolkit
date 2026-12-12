-- Silver episode structural segments (OP/ED intervals detected via Chromaprint).
-- Parallel to forced_alignments and derived from canonical_episode_inputs so both
-- Gold subtitles and uncaptioned full-episode ASR can mask OP/ED spans.

CREATE TABLE episode_structural_segments (
    canonical_id VARCHAR NOT NULL,
    namespace VARCHAR NOT NULL,
    series_id VARCHAR NOT NULL,
    episode VARCHAR NOT NULL,
    audio_capture_id VARCHAR NOT NULL,
    kind VARCHAR NOT NULL,
    cluster_label VARCHAR NOT NULL,
    start_s DOUBLE NOT NULL,
    end_s DOUBLE NOT NULL,
    duration_s DOUBLE NOT NULL,
    audio_duration_s DOUBLE NOT NULL,
    mean_sim DOUBLE NOT NULL,
    peer_count INTEGER NOT NULL,
    series_input_fingerprint VARCHAR NOT NULL,
    recipe_version VARCHAR NOT NULL,
    computed_at TIMESTAMPTZ NOT NULL,
    run_id VARCHAR
);
