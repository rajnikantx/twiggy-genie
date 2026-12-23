-- Phase 2: carts, confirmations and orders. Every row belongs to one user.

create table carts (
    id            bigint generated always as identity primary key,
    user_id       bigint not null references users (id) on delete cascade,
    restaurant_id text references restaurants (id),   -- null while the cart is empty
    status        text not null default 'ACTIVE' check (status in ('ACTIVE', 'ORDERED')),
    version       integer not null default 0,         -- goes up on every change
    created_at    timestamptz not null default now(),
    updated_at    timestamptz not null default now()
);
-- At most one open cart per user.
create unique index carts_one_active_per_user on carts (user_id) where status = 'ACTIVE';

create table cart_items (
    cart_id    bigint not null references carts (id) on delete cascade,
    dish_id    text not null references dishes (id),
    quantity   integer not null check (quantity between 1 and 50),
    unit_price integer not null,
    added_at   timestamptz not null default now(),
    primary key (cart_id, dish_id)
);

-- A confirmation is permission to order ONE exact cart, once, for a short time.
create table confirmations (
    id           text primary key,
    user_id      bigint not null references users (id) on delete cascade,
    cart_id      bigint not null references carts (id) on delete cascade,
    cart_version integer not null,
    cart_hash    text not null,
    total        integer not null,
    requires_ack boolean not null default false,
    created_at   timestamptz not null default now(),
    expires_at   timestamptz not null,
    used_at      timestamptz
);
create index confirmations_user_id_idx on confirmations (user_id);

create table orders (
    id              text primary key,
    user_id         bigint not null references users (id) on delete cascade,
    restaurant_id   text not null references restaurants (id),
    restaurant_name text not null,
    total           integer not null,
    address         text not null default '',
    city            text,
    eta_minutes     integer not null,
    -- unique: the database itself refuses a second order from one confirmation.
    confirmation_id text not null unique references confirmations (id),
    placed_at       timestamptz not null default now(),
    cancelled_at    timestamptz
);
create index orders_user_placed_idx on orders (user_id, placed_at desc);

-- A snapshot of what was ordered, so it never changes afterwards.
create table order_items (
    order_id   text not null references orders (id) on delete cascade,
    dish_id    text not null,
    name       text not null,
    quantity   integer not null,
    unit_price integer not null,
    primary key (order_id, dish_id)
);
