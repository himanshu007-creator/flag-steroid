-- flag-steroid schema. Idempotent; applied at startup. (ponytail: create_all-style DDL, alembic when a real prod DB exists)
CREATE TABLE IF NOT EXISTS steroid_meta (key text primary key, value text);

CREATE TABLE IF NOT EXISTS fs_environment (id int primary key, api_key text unique, name text, project_id int, project_name text, synced_at timestamptz);
CREATE TABLE IF NOT EXISTS fs_feature (id int primary key, project_id int, name text, type text, default_enabled bool, initial_value text, created_at timestamptz, synced_at timestamptz);
CREATE TABLE IF NOT EXISTS fs_mv_option (id int primary key, feature_id int, key text, string_value text, integer_value int, boolean_value bool, default_percentage_allocation float);
CREATE TABLE IF NOT EXISTS fs_segment (id int primary key, project_id int, name text, rules jsonb, synced_at timestamptz);
CREATE TABLE IF NOT EXISTS fs_experiment (id int primary key, environment_id int, feature_id int, name text, status text, started_at timestamptz, ended_at timestamptz,
  rollout jsonb, metrics jsonb, results jsonb, exposures jsonb, synced_at timestamptz);
CREATE TABLE IF NOT EXISTS fs_metric (id int primary key, environment_id int, name text, event text, aggregation text, direction text);

-- every webhook POST, byte-exact, even garbage. The never-5xx guarantee rests on this table.
CREATE TABLE IF NOT EXISTS raw_webhook (id bigserial primary key, seq bigint not null, kind text not null, received_at timestamptz not null,
  body bytea not null, sig_ok bool, headers jsonb, error text);
CREATE INDEX IF NOT EXISTS raw_webhook_time ON raw_webhook (received_at DESC);

CREATE TABLE IF NOT EXISTS identity_event (
  id bigserial primary key, seq bigint, received_at timestamptz not null, environment_id int not null, identity text not null,
  body_hash bytea not null, received_minute bigint not null, traits jsonb, segments jsonb, flags jsonb, in_experiments int[]);
CREATE UNIQUE INDEX IF NOT EXISTS identity_event_dedupe ON identity_event (body_hash, received_minute);  -- same bytes within the same minute = Flagsmith retry
CREATE INDEX IF NOT EXISTS identity_event_env_time ON identity_event (environment_id, received_at DESC);
CREATE INDEX IF NOT EXISTS identity_event_identity ON identity_event (environment_id, identity, received_at DESC);

-- one-off migration: the pre-D33 rollup table (never filled) lacked reason_kind; recreate it
DO $$ BEGIN IF EXISTS (select 1 from information_schema.tables where table_name='flag_eval_hourly') AND NOT EXISTS (select 1 from information_schema.columns where table_name='flag_eval_hourly' and column_name='reason_kind') THEN DROP TABLE flag_eval_hourly; END IF; END $$;
-- hourly rollup written by the ingest writer (ponytail: evaluations only; identities are counted from identity_event on demand)
CREATE TABLE IF NOT EXISTS flag_eval_hourly (environment_id int, feature text, value text, reason_kind text, hour timestamptz, evaluations bigint,
  primary key (environment_id, feature, value, reason_kind, hour));

CREATE TABLE IF NOT EXISTS audit_event (id bigint primary key, created_at timestamptz, log text, author_email text, author_id int, project_id int, environment_id int,
  related_object_type text, related_object_id int, raw jsonb, received_at timestamptz);
CREATE TABLE IF NOT EXISTS flag_change (id bigserial primary key, event_type text, feature_id int, feature text, environment_id int, changed_by text, changed_at timestamptz,
  previous_state jsonb, new_state jsonb, received_at timestamptz, unique (feature_id, environment_id, changed_at, event_type));

CREATE TABLE IF NOT EXISTS identity_value_change (id bigserial primary key, env_id int, identity text, feature text, old_value text, new_value text,
  cause text, cause_ref text, changed_at timestamptz, evidence text);
ALTER TABLE identity_value_change ADD COLUMN IF NOT EXISTS evidence text;
CREATE INDEX IF NOT EXISTS identity_value_change_ident ON identity_value_change (env_id, identity, feature, changed_at);
CREATE INDEX IF NOT EXISTS identity_value_change_ref ON identity_value_change (cause_ref);

CREATE TABLE IF NOT EXISTS check_run (id bigserial primary key, experiment_id int, ran_at timestamptz, status text, report jsonb);
CREATE TABLE IF NOT EXISTS check_state (experiment_id int, check_name text, status text, since timestamptz, consecutive int, primary key (experiment_id, check_name));
CREATE TABLE IF NOT EXISTS notify_deadletter (id bigserial primary key, target text, webhook_id text, status int, attempts int, body jsonb, failed_at timestamptz);
CREATE TABLE IF NOT EXISTS guard_arm (feature text, environment_id int, armed bool default false, dry_run bool default true, primary key (feature, environment_id));
CREATE TABLE IF NOT EXISTS guard_action (id bigserial primary key, at timestamptz, source text, feature text, environment_id int, alert text, dry_run bool, result text, before_state jsonb);
CREATE TABLE IF NOT EXISTS guard_event (id bigserial primary key, at timestamptz, guard text, severity text, feature text, environment_id int, change_id bigint, text text);
ALTER TABLE flag_change ADD COLUMN IF NOT EXISTS risk jsonb;
CREATE TABLE IF NOT EXISTS fs_feature_state (environment_id int, feature_id int, enabled bool, value text, segment_overrides int, synced_at timestamptz, primary key (environment_id, feature_id));
