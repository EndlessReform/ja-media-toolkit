-- Phase 4 Gold canonical aligned subtitles table (additive).
-- One episode-grain row per promoted canonical episode pointing to durable
-- model-agnostic S3 artifacts (.srt for human playback, .json for cue-grain
-- manifests consumed by downstream ASR benchmark/segment builders).

CREATE TABLE canonical_aligned_subtitles (
    canonical_id VARCHAR NOT NULL,
    namespace VARCHAR NOT NULL,
    series_id VARCHAR NOT NULL,
    episode VARCHAR NOT NULL,
    split VARCHAR NOT NULL,
    source_recipe_version VARCHAR NOT NULL,
    gold_recipe_version VARCHAR NOT NULL,
    source_ext VARCHAR NOT NULL,
    subtitle_id VARCHAR NOT NULL,
    subtitle_sha256 VARCHAR NOT NULL,
    audio_capture_id VARCHAR NOT NULL,
    audio_sha256 VARCHAR NOT NULL,
    audio_object_bucket VARCHAR NOT NULL,
    audio_object_key VARCHAR NOT NULL,
    audio_codec VARCHAR,
    audio_duration_s DOUBLE,
    local_mad_s DOUBLE NOT NULL,
    local_inlier_ratio_1s DOUBLE NOT NULL,
    total_cues INTEGER NOT NULL,
    gold_cue_count INTEGER NOT NULL,
    gold_speech_s DOUBLE NOT NULL,
    srt_object_bucket VARCHAR NOT NULL,
    srt_object_key VARCHAR NOT NULL,
    srt_sha256 VARCHAR NOT NULL,
    manifest_object_bucket VARCHAR NOT NULL,
    manifest_object_key VARCHAR NOT NULL,
    manifest_sha256 VARCHAR NOT NULL,
    computed_at TIMESTAMPTZ NOT NULL,
    run_id VARCHAR
);
