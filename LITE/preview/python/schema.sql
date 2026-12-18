CREATE TABLE IF NOT EXISTS hw7_preview_jobs (
    id uuid PRIMARY KEY,
    pathname text NOT NULL UNIQUE,
    media_type text NOT NULL CHECK (media_type IN ('video/mp4', 'video/webm')),
    expected_size integer NOT NULL CHECK (expected_size BETWEEN 1 AND 100000000),
    scenario text NOT NULL CHECK (scenario IN ('normal', 'retry', 'long')),
    state text NOT NULL DEFAULT 'awaiting_upload' CHECK (state IN (
        'awaiting_upload', 'enqueue_pending', 'queued', 'running', 'retry', 'succeeded', 'failed'
    )),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL DEFAULT now() + interval '1 hour',
    accepted_at timestamptz,
    started_at timestamptz,
    finished_at timestamptz,
    cleaned_at timestamptz,
    message_id text,
    error_code text,
    attempts integer NOT NULL DEFAULT 0,
    mock_transcriptions integer NOT NULL DEFAULT 0,
    mock_summaries integer NOT NULL DEFAULT 0,
    transcript text,
    result jsonb,
    CHECK (pathname = 'hw7-02b3/' || id::text || CASE media_type
        WHEN 'video/mp4' THEN '.mp4' ELSE '.webm' END)
);

CREATE TABLE IF NOT EXISTS hw7_preview_deliveries (
    job_id uuid NOT NULL REFERENCES hw7_preview_jobs(id),
    message_id text NOT NULL,
    delivery_count integer NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (job_id, message_id, delivery_count)
);
