-- PostgreSQL 17。仅在已发布旧版评测库上执行一次。新库请直接使用最新 ddl.sql。
-- 新表只引用既有记录，不改写历史样本、任务及结果。升级前备份，停写后执行整个事务。
BEGIN;
CREATE TABLE eval_suites (
    id VARCHAR(40) NOT NULL PRIMARY KEY,
    shop_id VARCHAR(100) NOT NULL,
    target VARCHAR(32) NOT NULL,
    name VARCHAR(100) NOT NULL,
    version INTEGER NOT NULL,
    threshold FLOAT NOT NULL,
    created_at BIGINT NOT NULL,
    reviewer VARCHAR(128) NOT NULL,
    manifest JSON NOT NULL,
    dataset_digest VARCHAR(64) NOT NULL,
    UNIQUE (shop_id, target, name, version)
);
CREATE INDEX ix_eval_suite_shop_created ON eval_suites (shop_id, created_at);
CREATE TABLE eval_controls (
    run_id VARCHAR(40) NOT NULL PRIMARY KEY REFERENCES eval_runs(id),
    shop_id VARCHAR(100) NOT NULL,
    suite_id VARCHAR(40) NOT NULL REFERENCES eval_suites(id),
    candidate_id VARCHAR(100),
    summary JSON NOT NULL,
    traces JSON NOT NULL
);
CREATE TABLE eval_case_refs (
    case_id VARCHAR(40) NOT NULL PRIMARY KEY REFERENCES eval_cases(id),
    shop_id VARCHAR(100) NOT NULL,
    event_key VARCHAR(64),
    parent_id VARCHAR(40) REFERENCES eval_cases(id),
    UNIQUE (shop_id, event_key),
    UNIQUE (shop_id, parent_id)
);
COMMIT;

-- 回退时暂停新任务并导出未完批次，停止签收。恢复旧应用但保留上述三张表和所有数据。
-- 旧应用无法继续新版任务，禁止在旧版续跑这些任务。重新部署新版后先做结构核查再恢复。
-- 不执行删除表或历史数据的脚本。若事务中途失败，回滚整个事务后从升级前版本重新核验。
