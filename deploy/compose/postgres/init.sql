-- Crewloom Cloud PostgreSQL Schema (Stage 2 Persistence Foundation)
-- PostgreSQL is the source of truth for team state, permissions, idempotency,
-- file metadata, final job states, and sanitized runtime audit records.

CREATE TABLE IF NOT EXISTS teams (
    team_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    revision BIGINT NOT NULL DEFAULT 0,
    created_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS team_memberships (
    team_id TEXT NOT NULL REFERENCES teams(team_id) ON DELETE CASCADE,
    actor_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('owner', 'admin', 'member', 'room-owner', 'team-runtime')),
    active BOOLEAN NOT NULL DEFAULT TRUE,
    permission_version BIGINT NOT NULL DEFAULT 1,
    updated_at BIGINT NOT NULL,
    PRIMARY KEY (team_id, actor_id)
);

CREATE TABLE IF NOT EXISTS room_memberships (
    team_id TEXT NOT NULL REFERENCES teams(team_id) ON DELETE CASCADE,
    room_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    joined_at BIGINT NOT NULL,
    PRIMARY KEY (team_id, room_id, actor_id),
    FOREIGN KEY (team_id, actor_id) REFERENCES team_memberships(team_id, actor_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_room_memberships_actor
    ON room_memberships (team_id, actor_id, room_id);

CREATE TABLE IF NOT EXISTS team_events (
    team_id TEXT NOT NULL REFERENCES teams(team_id) ON DELETE CASCADE,
    revision BIGINT NOT NULL,
    event_id TEXT NOT NULL,
    room_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    body TEXT NOT NULL,
    permission_version BIGINT NOT NULL,
    tombstoned BOOLEAN NOT NULL DEFAULT FALSE,
    created_at BIGINT NOT NULL,
    PRIMARY KEY (team_id, revision),
    UNIQUE (team_id, event_id)
);

CREATE INDEX IF NOT EXISTS idx_team_events_room
    ON team_events (team_id, room_id, revision);

CREATE TABLE IF NOT EXISTS idempotency_receipts (
    team_id TEXT NOT NULL REFERENCES teams(team_id) ON DELETE CASCADE,
    actor_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    action TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    response_json JSONB NOT NULL,
    created_at BIGINT NOT NULL,
    PRIMARY KEY (team_id, actor_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS file_objects (
    file_id TEXT PRIMARY KEY,
    upload_id TEXT UNIQUE,
    team_id TEXT NOT NULL REFERENCES teams(team_id) ON DELETE CASCADE,
    room_id TEXT NOT NULL,
    object_key TEXT NOT NULL UNIQUE,
    filename TEXT NOT NULL,
    size_bytes BIGINT NOT NULL CHECK (size_bytes > 0),
    part_size BIGINT NOT NULL DEFAULT 5242880 CHECK (part_size > 0),
    mime TEXT NOT NULL,
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
    backend TEXT NOT NULL DEFAULT 'minio',
    version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL CHECK (status IN ('uploading', 'completed', 'deleted')),
    created_by TEXT NOT NULL,
    created_at BIGINT NOT NULL,
    completed_at BIGINT
);

CREATE INDEX IF NOT EXISTS idx_file_objects_team_room
    ON file_objects (team_id, room_id, status);

CREATE TABLE IF NOT EXISTS file_upload_parts (
    file_id TEXT NOT NULL REFERENCES file_objects(file_id) ON DELETE CASCADE,
    part_number INTEGER NOT NULL CHECK (part_number >= 1),
    size_bytes BIGINT NOT NULL CHECK (size_bytes > 0),
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
    etag TEXT NOT NULL DEFAULT '',
    uploaded_at BIGINT NOT NULL,
    PRIMARY KEY (file_id, part_number)
);

CREATE TABLE IF NOT EXISTS job_queue (
    job_id TEXT PRIMARY KEY,
    team_id TEXT NOT NULL REFERENCES teams(team_id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    actor_id TEXT NOT NULL DEFAULT '',
    permission_version BIGINT NOT NULL DEFAULT 1,
    state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'done', 'dead_letter', 'cancelled')),
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    lease_token TEXT NOT NULL DEFAULT '',
    lease_until BIGINT NOT NULL DEFAULT 0,
    payload_json JSONB NOT NULL,
    result_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    error_text TEXT NOT NULL DEFAULT '',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE (team_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_job_queue_claim
    ON job_queue (state, lease_until, created_at);

CREATE TABLE IF NOT EXISTS runtime_audit (
    request_id TEXT PRIMARY KEY,
    team_hash TEXT NOT NULL,
    permission_version BIGINT NOT NULL,
    status TEXT NOT NULL,
    prompt_hash TEXT NOT NULL,
    provider_layer TEXT NOT NULL DEFAULT '',
    provider_name TEXT NOT NULL DEFAULT '',
    created_at BIGINT NOT NULL
);
