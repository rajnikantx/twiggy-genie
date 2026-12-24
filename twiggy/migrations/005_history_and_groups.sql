-- Chat history titles, and group orders.

-- A chat is listed by its title: the start of the user's first message.
alter table conversations add column title text not null default '';

-- A group order is placed from a snapshot cart that is never anyone's open cart.
alter table carts drop constraint carts_status_check;
alter table carts add constraint carts_status_check
    check (status in ('ACTIVE', 'ORDERED', 'GROUP'));

-- One host, one restaurant, a short code the others join with.
create table group_orders (
    id              text primary key,
    code            text not null unique,
    host_id         bigint not null references users (id) on delete cascade,
    restaurant_id   text not null references restaurants (id),
    status          text not null default 'OPEN'
                    check (status in ('OPEN', 'ORDERED', 'CANCELLED')),
    -- The confirmation issued by the latest preview. Any change clears it.
    confirmation_id text,
    order_id        text,
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now()
);
create index group_orders_host_idx on group_orders (host_id);

create table group_members (
    group_id  text not null references group_orders (id) on delete cascade,
    user_id   bigint not null references users (id) on delete cascade,
    joined_at timestamptz not null default now(),
    primary key (group_id, user_id)
);
create index group_members_user_idx on group_members (user_id);

-- Each line belongs to the member who added it, and is checked against THAT
-- member's diet and allergens.
create table group_items (
    group_id   text not null,
    user_id    bigint not null,
    dish_id    text not null references dishes (id),
    quantity   integer not null check (quantity between 1 and 50),
    unit_price integer not null,
    added_at   timestamptz not null default now(),
    primary key (group_id, user_id, dish_id),
    foreign key (group_id, user_id) references group_members (group_id, user_id) on delete cascade
);
