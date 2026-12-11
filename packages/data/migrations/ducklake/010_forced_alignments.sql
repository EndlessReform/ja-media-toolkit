-- Phase 3 Silver forced-alignment tables (additive).
-- One episode-level summary row and cue-level aligned timings per
-- (canonical_id, recipe_version), backed by content-addressed S3 markers.

CREATE TABLE forced_alignment_episodes (
    canonical_id VARCHAR NOT NULL,
    namespace VARCHAR NOT NULL,
    series_id VARCHAR NOT NULL,
    episode VARCHAR NOT NULL,
    audio_capture_id VARCHAR NOT NULL,
    audio_sha256 VARCHAR NOT NULL,
    audio_duration_s DOUBLE,
    subtitle_id VARCHAR,
    subtitle_sha256 VARCHAR,
    source_ext VARCHAR,
    candidate_rank INTEGER,
    status VARCHAR NOT NULL,
    reason VARCHAR NOT NULL,
    local_mad_s DOUBLE,
    local_inlier_ratio_1s DOUBLE,
    median_offset_s DOUBLE,
    span_ratio DOUBLE,
    cue_count INTEGER NOT NULL,
    dropped_style_cues INTEGER NOT NULL,
    wall_s DOUBLE,
    marker_key VARCHAR,
    input_fingerprint VARCHAR NOT NULL,
    recipe_version VARCHAR NOT NULL,
    computed_at TIMESTAMPTZ NOT NULL,
    run_id VARCHAR
);

CREATE TABLE forced_alignment_cues (
    canonical_id VARCHAR NOT NULL,
    recipe_version VARCHAR NOT NULL,
    cue_index INTEGER NOT NULL,
    source_index INTEGER NOT NULL,
    source_start_s DOUBLE NOT NULL,
    source_end_s DOUBLE NOT NULL,
    aligned_start_s DOUBLE NOT NULL,
    aligned_end_s DOUBLE NOT NULL,
    delta_start_s DOUBLE NOT NULL,
    local_residual_s DOUBLE NOT NULL,
    display_text VARCHAR NOT NULL,
    alignment_text VARCHAR NOT NULL,
    flags VARCHAR NOT NULL,
    computed_at TIMESTAMPTZ NOT NULL,
    run_id VARCHAR
);
