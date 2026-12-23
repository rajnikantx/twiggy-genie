-- Phase 1: accounts, profiles, tokens and the read-only catalogue.

create table app_meta (
    key   text primary key,
    value text not null
);

create table users (
    id            bigint generated always as identity primary key,
    email         text not null unique,          -- stored lower-case
    password_hash text,                          -- null for eval users: they cannot log in
    name          text not null default '',
    is_eval       boolean not null default false,
    created_at    timestamptz not null default now()
);

create table profiles (
    user_id    bigint primary key references users (id) on delete cascade,
    diet       text not null default 'nonveg'
               check (diet in ('veg', 'jain', 'eggetarian', 'nonveg')),
    allergens  text[] not null default '{}',
    city       text check (city is null or city in
               ('Bengaluru', 'Mumbai', 'Delhi', 'Hyderabad', 'Pune', 'Chennai')),
    address    text not null default '',
    lat        double precision,
    lng        double precision,
    budget     integer check (budget is null or budget > 0),
    updated_at timestamptz not null default now(),
    check ((lat is null) = (lng is null))
);

-- Only the SHA-256 of a token is stored, so a database leak does not leak logins.
create table api_tokens (
    id         bigint generated always as identity primary key,
    user_id    bigint not null references users (id) on delete cascade,
    token_hash text not null unique,
    kind       text not null check (kind in ('session', 'api', 'eval')),
    created_at timestamptz not null default now(),
    expires_at timestamptz not null,
    revoked_at timestamptz
);
create index api_tokens_user_id_idx on api_tokens (user_id);

create table restaurants (
    id          text primary key,                -- dataset id, e.g. R001
    name        text not null,
    city        text not null,
    cuisine     text not null,
    description text not null,
    lat         double precision not null,
    lng         double precision not null,
    rating      double precision not null,
    open_hours  text not null,
    is_open     boolean not null,
    price_band  integer not null
);
create index restaurants_city_idx on restaurants (city);

create table dishes (
    id            text primary key,              -- dataset id, e.g. D0001
    restaurant_id text not null references restaurants (id),
    name          text not null,
    base_name     text not null,                 -- name without "(Combo)", "(Large)" ...
    veg_type      text not null check (veg_type in ('veg', 'egg', 'nonveg')),
    jain_friendly boolean not null,
    spice_level   integer not null check (spice_level between 0 and 5),
    allergens     text[] not null default '{}',
    price         integer not null check (price > 0),
    prep_minutes  integer not null check (prep_minutes > 0),
    rating        double precision not null
);
create index dishes_restaurant_id_idx on dishes (restaurant_id);
