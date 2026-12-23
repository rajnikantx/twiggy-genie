-- Phase 5: Genie conversations. Each belongs to one user.

create table conversations (
    id          text primary key,
    user_id     bigint not null references users (id) on delete cascade,
    -- What Genie is waiting for: a confirmation id the user has not answered yet,
    -- whether the last turn was a clarifying question, limits said in chat.
    state       jsonb not null default '{}'::jsonb,
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now()
);
create index conversations_user_idx on conversations (user_id, updated_at desc);

create table messages (
    id              bigint generated always as identity primary key,
    conversation_id text not null references conversations (id) on delete cascade,
    role            text not null check (role in ('user', 'assistant')),
    content         text not null,
    trace           jsonb not null default '[]'::jsonb,   -- the tool calls of that turn
    at              timestamptz not null default now()
);
create index messages_conversation_idx on messages (conversation_id, id);
