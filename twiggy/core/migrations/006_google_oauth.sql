-- Google OAuth sign-in support: link accounts by stable Google subject id.

alter table users add column if not exists google_sub text unique;
