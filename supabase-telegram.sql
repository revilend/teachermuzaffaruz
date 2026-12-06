-- ============================================================
-- FILMLAR — TELEGRAM BOT ORQALI
-- Ustoz kinoni botga qo'shadi, bot Supabase'ga file_id va token yozadi,
-- ustoz havolani saytga qo'yadi, o'quvchi tugma orqali botda ko'radi.
-- Supabase → SQL Editor → Run.
-- ============================================================

-- Sayt: film kartochkasidagi rasm (poster)
alter table public.library_movies
  add column if not exists poster_url text not null default '';

-- Guruh biriktirish ixtiyoriy: guruh tanlanmasa ham film/manba saqlanadi
-- (group_id null bo'ladi, keyin tahrirlash orqali guruh qo'shiladi).
alter table public.library_movies alter column group_id drop not null;
alter table public.library_resources alter column group_id drop not null;

-- Botdagi kinolar: har bir kino uchun qisqa token va Telegram file_id
create table if not exists public.movie_telegram_files (
  id             bigint generated always as identity primary key,
  token          text not null unique,
  title          text not null default 'Film',
  file_id        text not null,
  file_type      text not null default 'video',   -- video | document
  file_unique_id text,
  duration       integer not null default 0,
  poster_url     text not null default '',
  teacher_id     bigint,
  created_at     timestamptz not null default now()
);
create index if not exists movie_telegram_files_created_idx
  on public.movie_telegram_files (created_at desc);

-- Kim qancha ko'rgani. Foiz faqat tugmaga tayanmaydi: bot film ochilgan
-- vaqtdan boshlab o'tgan vaqtni film davomiyligiga solishtiradi, ya'ni
-- o'quvchi tugmani bosib foizni sun'iy ko'tara olmaydi.
create table if not exists public.movie_telegram_views (
  id               bigint generated always as identity primary key,
  movie_token      text not null,
  telegram_user_id bigint not null,
  student_id       bigint,
  percent          integer not null default 0,   -- haqiqiy (vaqt bilan tekshirilgan) foiz
  claimed_percent  integer not null default 0,   -- o'quvchi bosgan foiz
  duration         integer not null default 0,   -- film davomiyligi (sekund)
  opens            integer not null default 0,   -- necha marta ochilgan
  events           integer not null default 0,   -- nechta progress tugmasi bosilgan
  trusted          boolean not null default false,
  finished         boolean not null default false,
  started_at       timestamptz,
  last_event_at    timestamptz,
  opened_at        timestamptz not null default now(),
  updated_at       timestamptz not null default now(),
  unique (movie_token, telegram_user_id)
);

-- Eski jadval bo'lsa — yangi ustunlarni qo'shamiz
alter table public.movie_telegram_views
  add column if not exists claimed_percent integer not null default 0,
  add column if not exists duration        integer not null default 0,
  add column if not exists opens           integer not null default 0,
  add column if not exists events          integer not null default 0,
  add column if not exists trusted         boolean not null default false,
  add column if not exists finished        boolean not null default false,
  add column if not exists started_at      timestamptz,
  add column if not exists last_event_at   timestamptz;

create index if not exists movie_telegram_views_token_idx
  on public.movie_telegram_views (movie_token, updated_at desc);

alter table public.movie_telegram_files enable row level security;
alter table public.movie_telegram_views enable row level security;

drop policy if exists "movie_telegram_files anon all" on public.movie_telegram_files;
create policy "movie_telegram_files anon all" on public.movie_telegram_files
  for all to anon, authenticated using (true) with check (true);

drop policy if exists "movie_telegram_views anon all" on public.movie_telegram_views;
create policy "movie_telegram_views anon all" on public.movie_telegram_views
  for all to anon, authenticated using (true) with check (true);

grant all on public.movie_telegram_files to anon, authenticated, service_role;
grant all on public.movie_telegram_views to anon, authenticated, service_role;
grant all on all sequences in schema public to anon, authenticated, service_role;

notify pgrst, 'reload schema';
