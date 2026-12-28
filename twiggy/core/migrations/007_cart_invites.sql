-- Shareable invite links tied directly to a host's active cart.
-- One active invite per cart; rotating replaces token_hash, and clearing or
-- ordering the cart revokes the link automatically.

create table cart_invites (
    cart_id     bigint primary key references carts (id) on delete cascade,
    token_hash  text not null unique,
    expires_at  timestamptz not null,
    created_at  timestamptz not null default now()
);
create index cart_invites_expires_idx on cart_invites (expires_at);
