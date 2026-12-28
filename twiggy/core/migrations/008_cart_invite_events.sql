-- Log items added by friends through a shared cart invite link so the host's
-- chat screen can announce who added which dish and quantity in real time.

create table cart_invite_events (
    id         bigserial primary key,
    cart_id    bigint not null references carts (id) on delete cascade,
    actor_name text not null,
    dish_id    text not null,
    dish_name  text not null,
    quantity   integer not null default 1 check (quantity between 1 and 50),
    created_at timestamptz not null default now()
);
create index cart_invite_events_cart_idx on cart_invite_events (cart_id, id);
