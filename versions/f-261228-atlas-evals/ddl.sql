-- PostgreSQL 17 首次部署基线，需在独立空库执行。重复执行会回滚，禁止覆盖已有表。

BEGIN;

CREATE TABLE atlas_accounts (
    id VARCHAR(64) NOT NULL,
    username VARCHAR(100) NOT NULL,
    name VARCHAR(120) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    role VARCHAR(24) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    enabled BOOLEAN NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (username)
);

CREATE TABLE atlas_audit (
    id VARCHAR(40) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    user_id VARCHAR(128) NOT NULL,
    action VARCHAR(160) NOT NULL,
    resource VARCHAR(512) NOT NULL,
    detail JSON NOT NULL,
    created_at BIGINT NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX ix_atlas_audit_shop_id ON atlas_audit (shop_id);

CREATE TABLE atlas_login_rate (
    key VARCHAR(64) NOT NULL,
    hits INTEGER NOT NULL,
    until BIGINT NOT NULL,
    PRIMARY KEY (key)
);

CREATE INDEX ix_atlas_login_rate_until ON atlas_login_rate (until);

CREATE TABLE eval_cases (
    id VARCHAR(40) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    source VARCHAR(24) NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    specimen JSON NOT NULL,
    created_at BIGINT NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, fingerprint)
);

CREATE INDEX ix_eval_case_shop_created ON eval_cases (shop_id, created_at, id);

CREATE TABLE eval_runs (
    id VARCHAR(40) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    created_at BIGINT NOT NULL,
    created_by VARCHAR(128) NOT NULL,
    status VARCHAR(24) NOT NULL,
    target VARCHAR(32) NOT NULL,
    judge VARCHAR(24) NOT NULL,
    threshold FLOAT NOT NULL,
    batch_size INTEGER NOT NULL,
    plan JSON NOT NULL,
    required JSON NOT NULL,
    request_key VARCHAR(100),
    signature VARCHAR(64) NOT NULL,
    baseline_id VARCHAR(40),
    owner VARCHAR(40),
    lease_until BIGINT NOT NULL,
    in_flight VARCHAR(40),
    summary JSON,
    PRIMARY KEY (id),
    UNIQUE (shop_id, request_key),
    FOREIGN KEY(baseline_id) REFERENCES eval_runs (id)
);

CREATE INDEX ix_eval_run_shop_created ON eval_runs (shop_id, created_at);

CREATE TABLE eval_model_comparisons (
    id VARCHAR(40) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    created_at BIGINT NOT NULL,
    report JSON NOT NULL,
    PRIMARY KEY (id)
);

CREATE TABLE eval_suites (
    id VARCHAR(40) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    target VARCHAR(32) NOT NULL,
    name VARCHAR(100) NOT NULL,
    version INTEGER NOT NULL,
    threshold DOUBLE PRECISION NOT NULL,
    created_at BIGINT NOT NULL,
    reviewer VARCHAR(128) NOT NULL,
    manifest JSON NOT NULL,
    dataset_digest VARCHAR(64) NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, target, name, version)
);

CREATE INDEX ix_eval_suite_shop_created ON eval_suites (shop_id, created_at);

CREATE TABLE atlas_sessions (
    digest VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    expires BIGINT NOT NULL,
    PRIMARY KEY (digest),
    FOREIGN KEY(user_id) REFERENCES atlas_accounts (id) ON DELETE CASCADE
);

CREATE INDEX ix_atlas_sessions_expires ON atlas_sessions (expires);

CREATE INDEX ix_atlas_sessions_user_id ON atlas_sessions (user_id);

CREATE TABLE eval_results (
    id VARCHAR(40) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    run_id VARCHAR(40) NOT NULL,
    case_id VARCHAR(40) NOT NULL,
    position INTEGER NOT NULL,
    evidence JSON NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, run_id, case_id),
    UNIQUE (shop_id, run_id, position),
    FOREIGN KEY(run_id) REFERENCES eval_runs (id),
    FOREIGN KEY(case_id) REFERENCES eval_cases (id)
);

CREATE TABLE eval_controls (
    run_id VARCHAR(40) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    suite_id VARCHAR(40) NOT NULL,
    candidate_id VARCHAR(100),
    summary JSON NOT NULL,
    traces JSON NOT NULL,
    PRIMARY KEY (run_id),
    FOREIGN KEY(run_id) REFERENCES eval_runs (id),
    FOREIGN KEY(suite_id) REFERENCES eval_suites (id)
);

CREATE TABLE eval_case_refs (
    case_id VARCHAR(40) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    event_key VARCHAR(64),
    parent_id VARCHAR(40),
    PRIMARY KEY (case_id),
    UNIQUE (shop_id, event_key),
    UNIQUE (shop_id, parent_id),
    FOREIGN KEY(case_id) REFERENCES eval_cases (id),
    FOREIGN KEY(parent_id) REFERENCES eval_cases (id)
);

COMMIT;
