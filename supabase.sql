-- ============================================================
-- English Teacher — Supabase jadvallari (Step 5: chat + audio)
-- Supabase Dashboard → SQL Editor → "New query" → shu faylni
-- joylashtirib → "Run" bosing.
--
-- Mavjud jadvallar: students, groups, attendance, grades, messages
-- Quyida faqat yetishmayotgan jadvallar yaratiladi (idempotent).
-- ============================================================

-- 1) Ovozli topshiriklar (Speaking audio inbox)
create table if not exists public.audio_submissions (
  id          bigint generated always as identity primary key,
  student_id  bigint not null references public.students (id) on delete cascade,
  date        date not null,
  url         text not null,              -- data URL (base64 audio)
  status      text not null default 'pending' check (status in ('pending', 'graded')),
  score       smallint check (score between 1 and 10),
  feedback    text,
  created_at  timestamptz not null default now()
);

create index if not exists audio_submissions_student_idx
  on public.audio_submissions (student_id, created_at);

-- 2) Xabarlar (chat) — agar allaqachon bo'lsa, e'tibor bermaydi
create table if not exists public.messages (
  id          bigint generated always as identity primary key,
  student_id  bigint not null references public.students (id) on delete cascade,
  sender      text not null check (sender in ('teacher', 'student')),
  text        text not null,
  created_at  timestamptz not null default now()
);

create index if not exists messages_student_idx
  on public.messages (student_id, created_at);
alter table public.messages add column if not exists edited_at timestamptz;
-- 2a) Chat biriktirmasi (rasm, video, audio yoki hujjat): {url, type, name, size, path, bucket}
alter table public.messages add column if not exists attachment jsonb;

-- 3) Telegram bot speaking topshiriklari (voice/video fayl IDlari)
create table if not exists public.speaking_submissions (
  id               bigint generated always as identity primary key,
  student_id       bigint references public.students (id) on delete cascade,
  media_type       text not null check (media_type in ('voice', 'video_note', 'video')),
  telegram_file_id text not null,
  status           text not null default 'kutilmoqda',
  score            smallint check (score between 1 and 10),
  feedback         text,
  created_at       timestamptz not null default now()
);

create index if not exists speaking_submissions_status_idx
  on public.speaking_submissions (status, created_at);
create index if not exists speaking_submissions_student_idx
  on public.speaking_submissions (student_id, created_at);

-- 3b) Agar jadval allaqachon eski ko'rinishda bo'lsa — yetishmayotgan
--     ustunlar qo'shiladi (idempotent, mavjud ma'lumotga tegmaydi)
alter table public.speaking_submissions add column if not exists student_id bigint references public.students (id) on delete cascade;
alter table public.speaking_submissions add column if not exists score smallint check (score between 1 and 10);
alter table public.speaking_submissions add column if not exists feedback text;
alter table public.speaking_submissions add column if not exists media_url text;
alter table public.speaking_submissions add column if not exists duration_sec integer;
alter table public.speaking_submissions add column if not exists look_away_count integer;
alter table public.speaking_submissions add column if not exists eye_contact_percent integer;

-- 4) Uyga vazifalar (homework) — ustoz qo'shadi, bot guruhga xabar qiladi
create table if not exists public.homework (
  id          bigint generated always as identity primary key,
  group_id    bigint not null references public.groups (id) on delete cascade,
  title       text not null,
  description text not null default '',
  due_date    date,
  media_url   text,      -- Rasm/video/audio faylining Supabase Storage havolasi
  media_type  text,        -- 'image', 'video', 'audio'
  created_at  timestamptz not null default now()
);

create index if not exists homework_group_idx
  on public.homework (group_id, created_at);
alter table public.homework enable row level security;
drop policy if exists "demo homework all" on public.homework;
create policy "demo homework all" on public.homework
  for all using (true) with check (true);

-- 5) O'quvchining Telegram hisobi (bot /login orqali ulanadi) va
--    ovozli topshirishga ruxsat bayrog'i
alter table public.students add column if not exists telegram_chat_id bigint;
alter table public.students add column if not exists voice_allowed boolean not null default true;
-- Saytda speaking topshirish alohida ruxsat: true bo'lsagina brauzerda video yoziladi.
-- false yoki ustun bo'lmasa — o'quvchi Telegram botga yo'naltiriladi.
alter table public.students add column if not exists web_speaking_allowed boolean not null default false;
alter table public.students add column if not exists payment_debt integer not null default 0;

-- Guruh oylik tolamasi
alter table public.groups add column if not exists monthly_fee integer not null default 0;

-- 5c) XAVFSIZLIK ESIZTMALARI
--   * public.students.password — SHA-256 xesh (64 ta hex belgi) ko'rinishida saqlanadi.
--     Yangi qo'shilgan yoki o'zgartirilgan parollar faqat xesh sifatida yoziladi.
--     Eski ochiq parollar orqaga moslik uchun qabul qilinadi (login paytida).
--   * Media fayllar: Supabase Storage'dagi 'homework_media' bucket (public read).
--     Dashboard → Storage → New bucket → nomi: homework_media → Public: ON.
--   * Fayl yuklash faqat sayt orqali; bot og'ir media fayllarni yubormaydi.

-- 6) RLS — demo uchun ochiq (anon kalit bilan to'liq o'qish/yozish)
alter table public.audio_submissions enable row level security;
alter table public.speaking_submissions enable row level security;
alter table public.messages enable row level security;
alter table public.homework enable row level security;

drop policy if exists "demo audio all" on public.audio_submissions;
create policy "demo audio all" on public.audio_submissions
  for all using (true) with check (true);

drop policy if exists "demo speaking_submissions all" on public.speaking_submissions;
create policy "demo speaking_submissions all" on public.speaking_submissions
  for all using (true) with check (true);

drop policy if exists "demo messages all" on public.messages;
create policy "demo messages all" on public.messages
  for all using (true) with check (true);

-- 6) Tizim sozlamalari — ustoz paroli shu jadvalda saqlanadi
--    (key: 'teacher_password' → login ekranida shu qiymat tekshiriladi)
create table if not exists public.bot_settings (
  key   text primary key,
  value text not null default ''
);
alter table public.bot_settings enable row level security;
drop policy if exists "demo bot_settings all" on public.bot_settings;
create policy "demo bot_settings all" on public.bot_settings
  for all using (true) with check (true);

-- 7) O'quvchining oxirgi kirgan qurilmasi va vaqti (nazorat)
--    brauzer navigator.userAgent dan yoziladi: 'Android (Chrome)', 'iPhone (Safari)'
alter table public.students add column if not exists last_device text;
alter table public.students add column if not exists last_seen timestamptz;

-- 8) Faol qurilmalar (Telegram kabi seanslar) — uzokdan chiqarib yuborish uchun
--    id: localStorage'dagi takrorlanmas session_id (UUID)
--    user_id: hisob logini (ustoz: 'm_amirov', o'quvchi: jadvaldagi login)
create table if not exists public.user_sessions (
  id          uuid primary key,
  user_type   text not null check (user_type in ('teacher', 'student')),
  user_id     text not null,
  device_name text not null default '',
  last_active timestamptz not null default now(),
  created_at  timestamptz not null default now()
);
create index if not exists user_sessions_user_idx
  on public.user_sessions (user_type, user_id);
alter table public.user_sessions enable row level security;
drop policy if exists "demo user_sessions all" on public.user_sessions;
create policy "demo user_sessions all" on public.user_sessions
  for all using (true) with check (true);

-- Realtime (ixtiyoriy): chat xabarlarini jonli yangilash uchun
-- Supabase Dashboard → Database → Replication → "messages" jadvalini yoqing.
--
-- Eslatma: hozirgi publishable kalit faqat o'qish/yozish beradi (DDL yo'q),
-- shuning uchun shu faylni bir marta ishga tushirish shart:


-- ============================================================
-- 9) Eng yangi qo'shilgan ustunlar va jadvallar (Moliya, To'lovlar, Outbox)
-- ============================================================

-- Guruhlar (maktab / repetitorlik va oylik to'lov)
alter table public.groups add column if not exists monthly_fee numeric default 0;
alter table public.groups add column if not exists group_type text default 'school';

-- O'quvchilar (to'lov qarzi, oxirgi to'lov tafsilotlari, xesh)
alter table public.students add column if not exists payment_debt numeric default 0;
alter table public.students add column if not exists last_paid_month text;
alter table public.students add column if not exists last_payment_info text;
alter table public.students add column if not exists password_hash text;
alter table public.students add column if not exists fee_period text;

-- Uyga vazifalar (ko'p faylli biriktirmalar: video, audio, rasm, pdf, doc)
alter table public.homework add column if not exists attachments jsonb default '[]'::jsonb;
alter table public.homework add column if not exists media_url text;
alter table public.homework add column if not exists media_type text;

-- 10) Telegram Outbox (Saytdan bot orqali o'quvchilarga to'lov/eslatma xabarlari yuborish)
create table if not exists public.telegram_outbox (
  id          bigint generated always as identity primary key,
  chat_id     text,
  student_id  bigint references public.students (id) on delete set null,
  text        text not null,
  status      text not null default 'pending' check (status in ('pending', 'sent', 'failed')),
  created_at  timestamptz not null default now()
);
create index if not exists telegram_outbox_status_idx on public.telegram_outbox (status, created_at);
alter table public.telegram_outbox enable row level security;
drop policy if exists "demo telegram_outbox all" on public.telegram_outbox;
create policy "demo telegram_outbox all" on public.telegram_outbox
  for all using (true) with check (true);

-- 11) To'lovlar tarixi (payments / student_payments)
create table if not exists public.payments (
  id          bigint generated always as identity primary key,
  student_id  bigint not null references public.students (id) on delete cascade,
  amount      numeric not null default 0,
  note        text,
  period      text,
  created_at  timestamptz not null default now()
);
create index if not exists payments_student_idx on public.payments (student_id, created_at);
alter table public.payments enable row level security;
drop policy if exists "demo payments all" on public.payments;
create policy "demo payments all" on public.payments
  for all using (true) with check (true);

create table if not exists public.student_payments (
  id          bigint generated always as identity primary key,
  student_id  bigint not null references public.students (id) on delete cascade,
  group_id    bigint references public.groups (id) on delete set null,
  month_key   text,
  month_name  text,
  amount_due  numeric default 0,
  amount_paid numeric default 0,
  is_paid     boolean default false,
  paid_at     timestamptz,
  note        text,
  created_at  timestamptz default now()
);
alter table public.student_payments enable row level security;
drop policy if exists "demo student_payments all" on public.student_payments;
create policy "demo student_payments all" on public.student_payments
  for all using (true) with check (true);

-- 12) Oylik to'lovlar jadvali (monthly_fees — har bir oy uchun guruh narxi)
create table if not exists public.monthly_fees (
  id          bigint generated always as identity primary key,
  group_id    bigint not null references public.groups (id) on delete cascade,
  period      text not null,
  month_key   text,
  amount      numeric not null default 0,
  created_at  timestamptz not null default now(),
  unique (group_id, period)
);
create index if not exists monthly_fees_group_idx on public.monthly_fees (group_id, period);
alter table public.monthly_fees enable row level security;
drop policy if exists "demo monthly_fees all" on public.monthly_fees;
create policy "demo monthly_fees all" on public.monthly_fees
  for all using (true) with check (true);

-- 13) 1-on-1 Speaking Slotlari (speaking_slots)
create table if not exists public.speaking_slots (
  id          bigint generated always as identity primary key,
  date        date not null,
  start_time  text not null,
  end_time    text not null,
  student_id  bigint references public.students (id) on delete set null,
  score       smallint check (score between 1 and 10),
  created_at  timestamptz not null default now()
);
create index if not exists speaking_slots_date_idx on public.speaking_slots (date);
alter table public.speaking_slots enable row level security;
drop policy if exists "demo speaking_slots all" on public.speaking_slots;
create policy "demo speaking_slots all" on public.speaking_slots
  for all using (true) with check (true);

-- 14) To'lov cheklari (payment_receipts — o'quvchi chek yuklaydi, botda ustoz tasdiqlaydi)
create table if not exists public.payment_receipts (
  id          bigint generated always as identity primary key,
  student_id  bigint not null references public.students (id) on delete cascade,
  month_key   text not null,
  amount      numeric not null default 0,
  receipt_url text not null,
  status      text not null default 'kutilmoqda' check (status in ('kutilmoqda', 'tasdiqlandi', 'rad_etildi')),
  created_at  timestamptz not null default now()
);
create index if not exists payment_receipts_student_idx on public.payment_receipts (student_id, created_at);
create index if not exists payment_receipts_status_idx on public.payment_receipts (status, created_at);
alter table public.payment_receipts enable row level security;
drop policy if exists "demo payment_receipts all" on public.payment_receipts;
create policy "demo payment_receipts all" on public.payment_receipts
  for all using (true) with check (true);

-- Ikki tomonlama to'lov xabarnomalari (kanal + ustoz lichkasi) va rad sabablari uchun
alter table public.payment_receipts add column if not exists note text;
alter table public.payment_receipts add column if not exists admin_message_id bigint;
alter table public.payment_receipts add column if not exists admin_chat_id text;
alter table public.payment_receipts add column if not exists channel_message_id bigint;
alter table public.payment_receipts add column if not exists channel_chat_id text;
-- Har bir adminning chek xabari: [{"chat_id": "...", "message_id": ...}]
alter table public.payment_receipts add column if not exists admin_messages jsonb default '[]'::jsonb;

-- payments_channel_id sozlamasi
insert into public.bot_settings (key, value) values
  ('payments_channel_id', '')
on conflict (key) do nothing;

-- Ustoz Telegram ID (ixtiyoriy): saytga speaking videosi kelganda
-- telegram_outbox orqali ustozga xabar yuborish uchun shu yerga yozing.
insert into public.bot_settings (key, value) values
  ('teacher_telegram_id', '')
on conflict (key) do nothing;

-- ============================================================
-- 15) Xavfsizlik: telefon/Gmail, bir martalik kodlar (2FA, parol tiklash)
-- ============================================================

-- O'quvchining telefon raqami va Gmail manzili (parolni tiklash uchun)
alter table public.students add column if not exists phone text;
alter table public.students add column if not exists email text;
-- Gmail manzil 6 xonali kod bilan tasdiqlanmaguncha false qoladi
alter table public.students add column if not exists email_verified boolean not null default false;

-- Bir martalik kodlar: 'reset' (parolni tiklash) yoki 'teacher_2fa' (ustoz 2-bosqichi)
create table if not exists public.auth_codes (
  id          bigint generated always as identity primary key,
  purpose     text not null default 'reset' check (purpose in ('reset', 'teacher_2fa', 'verify_email')),
  student_id  bigint references public.students (id) on delete cascade,
  contact     text,
  code        text not null,
  expires_at  timestamptz not null,
  used        boolean not null default false,
  created_at  timestamptz not null default now()
);
-- Eski bazalarda CHECK'ni 'verify_email' bilan yangilaymiz
alter table public.auth_codes drop constraint if exists auth_codes_purpose_check;
alter table public.auth_codes add constraint auth_codes_purpose_check
  check (purpose in ('reset', 'teacher_2fa', 'verify_email'));

create index if not exists auth_codes_code_idx on public.auth_codes (purpose, code, used);
create index if not exists auth_codes_student_idx on public.auth_codes (student_id, created_at);

-- Gmail outbox: sayt yozadi, bot smtplib orqali yuboradi
create table if not exists public.email_outbox (
  id          bigint generated always as identity primary key,
  to_email    text not null,
  subject     text not null,
  body_html   text not null,
  status      text not null default 'pending',
  created_at  timestamptz not null default now()
);
create index if not exists email_outbox_status_idx on public.email_outbox (status, created_at);

-- RLS: demo loyiha uchun ochiq (anon kalit bilan o'qish/yozish)
alter table public.auth_codes enable row level security;
alter table public.email_outbox enable row level security;

drop policy if exists "demo auth_codes all" on public.auth_codes;
create policy "demo auth_codes all" on public.auth_codes
  for all using (true) with check (true);

drop policy if exists "demo email_outbox all" on public.email_outbox;
create policy "demo email_outbox all" on public.email_outbox
  for all using (true) with check (true);

-- Jadval/sekvenslarga to'liq ruxsat (anon, authenticated, service_role)
grant usage on schema public to anon, authenticated, service_role;
grant all on public.auth_codes to anon, authenticated, service_role;
grant all on public.email_outbox to anon, authenticated, service_role;
grant all on all sequences in schema public to anon, authenticated, service_role;

-- PostgREST sxema keshini yangilash (yangi jadvallar darhol ko'rinadi)
notify pgrst, 'reload schema';

-- ============================================================
-- 16. UYGA VAZIFA TOPSHIRIQLARI (o'quvchi yuklaydi, ustoz komentariya yozadi)
-- ============================================================
-- Ustoz ruxsati: o'quvchi saytdan uyga vazifa fayllarini yuklay oladimi
alter table public.students add column if not exists homework_upload_allowed boolean not null default false;

create table if not exists public.homework_submissions (
  id              bigint generated always as identity primary key,
  student_id      bigint not null references public.students (id) on delete cascade,
  homework_id     bigint not null references public.homework (id) on delete cascade,
  student_name    text not null default '',              -- ro'yxatda tez ko'rsatish uchun
  group_name      text not null default '',
  status          text not null default 'yangi',
  files           jsonb not null default '[]'::jsonb,   -- [{url, type, name, size}]
  note            text not null default '',
  teacher_comment text not null default '',
  commented_at    timestamptz,
  created_at      timestamptz not null default now(),
  updated_at      timestamptz not null default now(),
  unique (student_id, homework_id)
);
-- Eski o'rnatishlar uchun (idempotent)
alter table public.homework_submissions add column if not exists student_name text not null default '';
alter table public.homework_submissions add column if not exists group_name text not null default '';
alter table public.homework_submissions add column if not exists status text not null default 'yangi';

create index if not exists homework_submissions_hw_idx
  on public.homework_submissions (homework_id, created_at desc);
create index if not exists homework_submissions_student_idx
  on public.homework_submissions (student_id, created_at desc);

alter table public.homework_submissions enable row level security;
-- Demo loyiha: anon kalit bilan ochiq (bot va sayt bir xil kalitdan foydalanadi)
drop policy if exists "demo homework_submissions all" on public.homework_submissions;
create policy "demo homework_submissions all" on public.homework_submissions
  for all using (true) with check (true);

grant all on public.homework_submissions to anon, authenticated, service_role;
grant all on all sequences in schema public to anon, authenticated, service_role;

notify pgrst, 'reload schema';

-- ============================================================
-- 17. STORAGE: homework-media bucket + anon ruxsatlar
-- ============================================================
-- O'quvchi saytdan fayl yuklaganda "403 / new row violates row-level
-- security policy" bermasligi uchun bucket public bo'lishi va
-- storage.objects ustida anon INSERT/SELECT policy'lari bo'lishi kerak.

insert into storage.buckets (id, name, public, file_size_limit)
values ('homework-media', 'homework-media', true, 52428800)
on conflict (id) do update
  set public = true,
      file_size_limit = 52428800;

-- storage.objects da RLS odatda yoqilgan; policy'lar faqat shu bucket bilan chegaralanadi
drop policy if exists "homework-media anon select" on storage.objects;
create policy "homework-media anon select" on storage.objects
  for select to anon, authenticated
  using (bucket_id = 'homework-media');

drop policy if exists "homework-media anon insert" on storage.objects;
create policy "homework-media anon insert" on storage.objects
  for insert to anon, authenticated
  with check (bucket_id = 'homework-media');

drop policy if exists "homework-media anon update" on storage.objects;
create policy "homework-media anon update" on storage.objects
  for update to anon, authenticated
  using (bucket_id = 'homework-media')
  with check (bucket_id = 'homework-media');

drop policy if exists "homework-media anon delete" on storage.objects;
create policy "homework-media anon delete" on storage.objects
  for delete to anon, authenticated
  using (bucket_id = 'homework-media');

-- ==================== MOCK TESTS ====================
-- Ustoz yaratgan mock testlar (payload — to'liq ta'rif).
-- group_ids — shu test biriktirilgan guruhlar ro'yxati (JSON massiv).
create table if not exists public.mock_tests (
  id text primary key,
  title text not null default '',
  category text,
  group_ids jsonb not null default '[]'::jsonb,
  payload jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
-- Eski o'rnatishlar uchun ustunlar (avval natijalar shu jadvalda saqlanardi)
alter table public.mock_tests add column if not exists title text not null default '';
alter table public.mock_tests add column if not exists group_ids jsonb not null default '[]'::jsonb;
create index if not exists mock_tests_cat_idx on public.mock_tests (category, updated_at desc);
create index if not exists mock_tests_group_idx on public.mock_tests using gin (group_ids);
alter table public.mock_tests enable row level security;
drop policy if exists "mock_tests anon all" on public.mock_tests;
create policy "mock_tests anon all" on public.mock_tests
  for all to anon, authenticated using (true) with check (true);

-- O'quvchilar mock urinishlari (payload — to'liq urinish JSON ko'rinishida).
create table if not exists public.mock_attempts (
  id text primary key,
  student_id bigint references public.students (id) on delete cascade,
  sid text,
  category text,
  payload jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index if not exists mock_attempts_sid_idx on public.mock_attempts (sid, updated_at desc);
create index if not exists mock_attempts_cat_idx on public.mock_attempts (category, updated_at desc);
alter table public.mock_attempts enable row level security;
drop policy if exists "mock_attempts anon all" on public.mock_attempts;
create policy "mock_attempts anon all" on public.mock_attempts
  for all to anon, authenticated using (true) with check (true);

-- ============================================================
-- 18. FOYDALI MANBALAR VA FILMLAR
-- ============================================================
-- Ustoz repititorlik guruhlariga fayl/manba va film yuklaydi.
create table if not exists public.library_resources (
  id          bigint generated always as identity primary key,
  group_id    bigint not null references public.groups (id) on delete cascade,
  title       text not null default '',
  files       jsonb not null default '[]'::jsonb,   -- [{url, type, name, size}]
  created_at  timestamptz not null default now()
);
create index if not exists library_resources_group_idx
  on public.library_resources (group_id, created_at desc);

create table if not exists public.library_movies (
  id          bigint generated always as identity primary key,
  group_id    bigint not null references public.groups (id) on delete cascade,
  title       text not null default '',
  video_url   text not null,
  video_name  text not null default '',
  created_at  timestamptz not null default now()
);
create index if not exists library_movies_group_idx
  on public.library_movies (group_id, created_at desc);

-- Ustoz filmni yuklab olishga ruxsat beradimi (standart: yo'q)
alter table public.library_movies
  add column if not exists allow_download boolean not null default false;

-- Film kartochkasidagi rasm (poster)
alter table public.library_movies
  add column if not exists poster_url text not null default '';

-- Subtitrlar: ustoz yuklagan (lang='manual') yoki bot avtomatik tayyorlagan.
-- status: pending → processing → ready | failed
create table if not exists public.library_movie_cues (
  id          bigint generated always as identity primary key,
  movie_id    bigint not null references public.library_movies (id) on delete cascade,
  lang        text not null default '',
  status      text not null default 'pending' check (status in ('pending', 'processing', 'ready', 'failed')),
  cues        jsonb not null default '[]'::jsonb,   -- [{start, end, text}]
  job_id      text,
  error       text,
  updated_at  timestamptz not null default now(),
  unique (movie_id)
);
create index if not exists library_movie_cues_status_idx
  on public.library_movie_cues (status, updated_at);

-- Faqat uzluksiz (pauzasiz, o'tkazib yuborishsiz) ko'rilgan vaqt.
create table if not exists public.library_movie_watch (
  id              bigint generated always as identity primary key,
  movie_id        bigint not null references public.library_movies (id) on delete cascade,
  student_id      bigint not null references public.students (id) on delete cascade,
  seconds         integer not null default 0,
  streak_seconds  integer not null default 0,
  last_position   integer not null default 0,
  updated_at      timestamptz not null default now(),
  unique (movie_id, student_id)
);
create index if not exists library_movie_watch_student_idx
  on public.library_movie_watch (student_id, updated_at desc);

alter table public.library_resources enable row level security;
alter table public.library_movies enable row level security;
alter table public.library_movie_cues enable row level security;
alter table public.library_movie_watch enable row level security;

drop policy if exists "library_resources anon all" on public.library_resources;
create policy "library_resources anon all" on public.library_resources
  for all to anon, authenticated using (true) with check (true);

drop policy if exists "library_movies anon all" on public.library_movies;
create policy "library_movies anon all" on public.library_movies
  for all to anon, authenticated using (true) with check (true);

drop policy if exists "library_movie_cues anon all" on public.library_movie_cues;
create policy "library_movie_cues anon all" on public.library_movie_cues
  for all to anon, authenticated using (true) with check (true);

drop policy if exists "library_movie_watch anon all" on public.library_movie_watch;
create policy "library_movie_watch anon all" on public.library_movie_watch
  for all to anon, authenticated using (true) with check (true);

grant all on public.library_resources to anon, authenticated, service_role;
grant all on public.library_movies to anon, authenticated, service_role;
grant all on public.library_movie_cues to anon, authenticated, service_role;
grant all on public.library_movie_watch to anon, authenticated, service_role;
grant all on all sequences in schema public to anon, authenticated, service_role;

notify pgrst, 'reload schema';
