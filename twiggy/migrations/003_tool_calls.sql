-- Phase 3: one row per MCP tool call. The honest source for "average tool
-- calls" and latency in the evals, and an audit trail of what an agent did.

create table tool_calls (
    id         bigint generated always as identity primary key,
    user_id    bigint references users (id) on delete cascade,  -- null: caller not identified
    tool       text not null,
    ok         boolean not null,
    error_code text,
    latency_ms integer not null,
    at         timestamptz not null default now()
);
create index tool_calls_user_at_idx on tool_calls (user_id, at);
