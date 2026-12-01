-- Interconnection Headroom Atlas: accounts, applications, the shared interest layer and introductions.
--
-- Target: Supabase (Postgres 15+, auth.users and auth.uid() provided by Supabase Auth).
-- Run once in the Supabase SQL editor, or `supabase db push`. Safe to re-run.
--
-- Privacy model. Everything a user saves is private (row-level security). Other users only ever see:
--   1. how many *other* applicants saved a site at the same substation in the last 365 days, and only
--      from 3 up (fewer would point at individuals);
--   2. the name and company of applicants who chose to be visible, shown only to applicants who are
--      visible themselves and saved a site at the same substation (give to get);
--   3. each other's email, once an introduction request has been accepted.
-- The map talks to the database only through the functions at the end (PostgREST RPC).

-- ---------------------------------------------------------------------------------------------------------
-- tables
-- ---------------------------------------------------------------------------------------------------------
create table if not exists public.profiles (
  id               uuid primary key references auth.users (id) on delete cascade,
  display_name     text check (char_length(display_name) <= 80),
  company          text check (char_length(company) <= 120),
  role             text not null default 'developer'
                   check (role in ('developer', 'data_center', 'investor', 'utility', 'other')),
  visible_to_peers boolean not null default false,   -- opt-in to be shown to applicants at the same substations
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now()
);

create table if not exists public.applications (
  id             uuid primary key default gen_random_uuid(),
  owner_id       uuid not null references public.profiles (id) on delete cascade,
  name           text not null default 'Untitled application' check (char_length(name) <= 120),
  tech           text not null default 'Solar' check (char_length(tech) <= 40),
  mw             numeric not null default 200 check (mw > 0 and mw <= 10000),
  target_year    int check (target_year between 2000 and 2100),
  service        text not null default 'ERIS' check (service in ('ERIS', 'NRIS')),
  in_queue       boolean not null default false,
  stage          text not null default 'Not filed yet'
                 check (stage in ('Not filed yet', 'Early study', 'Late study', 'IA signed', 'Construction')),
  queue_year     int check (queue_year between 1990 and 2100),
  study_cost_kw  numeric check (study_cost_kw >= 0),
  permits        text check (char_length(permits) <= 40),
  opposition     text check (char_length(opposition) <= 40),
  offtake        text check (char_length(offtake) <= 40),
  radius_mi      numeric not null default 10 check (radius_mi > 0 and radius_mi <= 3000),
  chosen_site_id uuid,
  status         text not null default 'screening'
                 check (status in ('screening', 'filed', 'withdrawn', 'built', 'archived')),
  notes          text check (char_length(notes) <= 4000),
  created_at     timestamptz not null default now(),
  updated_at     timestamptz not null default now()
);
create index if not exists applications_owner_idx on public.applications (owner_id, updated_at desc);

create table if not exists public.application_sites (
  id             uuid primary key default gen_random_uuid(),
  application_id uuid not null references public.applications (id) on delete cascade,
  position       smallint not null default 0,
  label          text check (char_length(label) <= 120),
  lat            double precision not null check (lat between -90 and 90),
  lon            double precision not null check (lon between -180 and 180),
  bus_node       bigint,                -- nearest modelled substation (id in map/data/buses.json)
  estimate       jsonb,                 -- what the map showed when saved: chances, fit, $/kW, projects, data version
  estimated_at   timestamptz,
  created_at     timestamptz not null default now()
);
create index if not exists application_sites_app_idx on public.application_sites (application_id);
create index if not exists application_sites_node_idx on public.application_sites (bus_node);

do $$ begin
  alter table public.applications add constraint applications_chosen_site_fk
    foreign key (chosen_site_id) references public.application_sites (id) on delete set null;
exception when duplicate_object then null; end $$;

create table if not exists public.intro_requests (
  id          uuid primary key default gen_random_uuid(),
  from_id     uuid not null references public.profiles (id) on delete cascade,
  to_id       uuid not null references public.profiles (id) on delete cascade,
  bus_node    bigint not null,
  message     text check (char_length(message) <= 500),
  status      text not null default 'pending' check (status in ('pending', 'accepted', 'declined')),
  created_at  timestamptz not null default now(),
  answered_at timestamptz,
  check (from_id <> to_id),
  unique (from_id, to_id, bus_node)
);

-- keep updated_at current
create or replace function public.touch_updated_at() returns trigger language plpgsql as $$
begin new.updated_at := now(); return new; end $$;
drop trigger if exists profiles_touch on public.profiles;
create trigger profiles_touch before update on public.profiles for each row execute function public.touch_updated_at();
drop trigger if exists applications_touch on public.applications;
create trigger applications_touch before update on public.applications for each row execute function public.touch_updated_at();

-- every new sign-up gets a profile
create or replace function public.handle_new_user() returns trigger
language plpgsql security definer set search_path = public as $$
begin insert into public.profiles (id) values (new.id) on conflict (id) do nothing; return new; end $$;
drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created after insert on auth.users for each row execute function public.handle_new_user();

-- ---------------------------------------------------------------------------------------------------------
-- row-level security: users reach only their own rows; the functions below are the only shared views
-- ---------------------------------------------------------------------------------------------------------
alter table public.profiles enable row level security;
alter table public.applications enable row level security;
alter table public.application_sites enable row level security;
alter table public.intro_requests enable row level security;

drop policy if exists profiles_own on public.profiles;
create policy profiles_own on public.profiles for all to authenticated
  using (id = auth.uid()) with check (id = auth.uid());

drop policy if exists applications_own on public.applications;
create policy applications_own on public.applications for all to authenticated
  using (owner_id = auth.uid()) with check (owner_id = auth.uid());

drop policy if exists sites_own on public.application_sites;
create policy sites_own on public.application_sites for all to authenticated
  using (exists (select 1 from public.applications a where a.id = application_id and a.owner_id = auth.uid()))
  with check (exists (select 1 from public.applications a where a.id = application_id and a.owner_id = auth.uid()));

drop policy if exists intros_read_own on public.intro_requests;
create policy intros_read_own on public.intro_requests for select to authenticated
  using (from_id = auth.uid() or to_id = auth.uid());

revoke all on public.profiles, public.applications, public.application_sites, public.intro_requests from anon;
grant select, insert, update, delete on public.profiles, public.applications, public.application_sites to authenticated;
grant select on public.intro_requests to authenticated;

-- ---------------------------------------------------------------------------------------------------------
-- functions called by the map (supabase.rpc)
-- ---------------------------------------------------------------------------------------------------------
create or replace function public.require_user() returns uuid language plpgsql stable as $$
declare v uuid := auth.uid();
begin
  if v is null then raise exception 'not signed in' using errcode = '28000'; end if;
  return v;
end $$;

create or replace function public.ensure_profile() returns void language plpgsql as $$
begin insert into public.profiles (id) values (public.require_user()) on conflict (id) do nothing; end $$;

create or replace function public.get_profile() returns jsonb language plpgsql as $$
begin
  perform public.ensure_profile();
  return (select jsonb_build_object('display_name', display_name, 'company', company, 'role', role,
                                    'visible_to_peers', visible_to_peers)
          from public.profiles where id = auth.uid());
end $$;

create or replace function public.save_profile(p jsonb) returns jsonb language plpgsql as $$
begin
  perform public.ensure_profile();
  update public.profiles set
    display_name     = nullif(trim(p ->> 'display_name'), ''),
    company          = nullif(trim(p ->> 'company'), ''),
    role             = coalesce(nullif(p ->> 'role', ''), role),
    visible_to_peers = coalesce((p ->> 'visible_to_peers')::boolean, visible_to_peers)
  where id = auth.uid();
  return public.get_profile();
end $$;

-- one call saves the application and replaces its list of sites (ids may come from the browser)
create or replace function public.save_application(p jsonb) returns jsonb language plpgsql as $$
declare
  v_id     uuid := nullif(p ->> 'id', '')::uuid;
  v_site   jsonb;
  v_sid    uuid;
  v_keep   uuid[] := '{}';
  v_out    jsonb := '[]';
  v_chosen uuid;
  v_pos    int := 0;
begin
  perform public.ensure_profile();
  if jsonb_array_length(coalesce(p -> 'sites', '[]')) > 20 then raise exception 'at most 20 sites per application'; end if;
  if v_id is not null and exists (select 1 from public.applications where id = v_id) then
    update public.applications set
      name = coalesce(nullif(trim(p ->> 'name'), ''), 'Untitled application'), tech = coalesce(p ->> 'tech', tech),
      mw = coalesce((p ->> 'mw')::numeric, mw), target_year = (p ->> 'target_year')::int,
      service = coalesce(p ->> 'service', service), in_queue = coalesce((p ->> 'in_queue')::boolean, false),
      stage = coalesce(p ->> 'stage', stage), queue_year = (p ->> 'queue_year')::int,
      study_cost_kw = (p ->> 'study_cost_kw')::numeric, permits = p ->> 'permits', opposition = p ->> 'opposition',
      offtake = p ->> 'offtake', radius_mi = coalesce((p ->> 'radius_mi')::numeric, radius_mi),
      status = coalesce(p ->> 'status', status), notes = p ->> 'notes'
    where id = v_id;
  else
    insert into public.applications (id, owner_id, name, tech, mw, target_year, service, in_queue, stage, queue_year,
                                     study_cost_kw, permits, opposition, offtake, radius_mi, status, notes)
    values (coalesce(v_id, gen_random_uuid()), auth.uid(), coalesce(nullif(trim(p ->> 'name'), ''), 'Untitled application'),
            coalesce(p ->> 'tech', 'Solar'), coalesce((p ->> 'mw')::numeric, 200), (p ->> 'target_year')::int,
            coalesce(p ->> 'service', 'ERIS'), coalesce((p ->> 'in_queue')::boolean, false),
            coalesce(p ->> 'stage', 'Not filed yet'), (p ->> 'queue_year')::int, (p ->> 'study_cost_kw')::numeric,
            p ->> 'permits', p ->> 'opposition', p ->> 'offtake', coalesce((p ->> 'radius_mi')::numeric, 10),
            coalesce(p ->> 'status', 'screening'), p ->> 'notes')
    returning id into v_id;
  end if;

  for v_site in select value from jsonb_array_elements(coalesce(p -> 'sites', '[]')) loop
    v_sid := nullif(v_site ->> 'id', '')::uuid;
    if v_sid is not null and exists (select 1 from public.application_sites where id = v_sid and application_id <> v_id) then
      raise exception 'site % belongs to another application', v_sid;
    end if;
    insert into public.application_sites (id, application_id, position, label, lat, lon, bus_node, estimate, estimated_at)
    values (coalesce(v_sid, gen_random_uuid()), v_id, v_pos, left(v_site ->> 'label', 120), (v_site ->> 'lat')::float8,
            (v_site ->> 'lon')::float8, (v_site ->> 'bus_node')::bigint, v_site -> 'estimate',
            case when v_site ? 'estimate' then now() end)
    on conflict (id) do update set position = excluded.position, label = excluded.label, lat = excluded.lat,
      lon = excluded.lon, bus_node = excluded.bus_node, estimate = excluded.estimate, estimated_at = excluded.estimated_at
    returning id into v_sid;
    v_keep := v_keep || v_sid;
    v_out := v_out || jsonb_build_object('id', v_sid, 'position', v_pos);
    if coalesce((v_site ->> 'chosen')::boolean, false) then v_chosen := v_sid; end if;
    v_pos := v_pos + 1;
  end loop;
  delete from public.application_sites where application_id = v_id and not (id = any (v_keep));
  update public.applications set chosen_site_id = v_chosen where id = v_id;
  return jsonb_build_object('id', v_id, 'updated_at', (select updated_at from public.applications where id = v_id),
                            'sites', v_out);
end $$;

create or replace function public.list_applications()
returns table (id uuid, name text, tech text, mw numeric, stage text, status text, n_sites int, updated_at timestamptz)
language sql stable as $$
  select a.id, a.name, a.tech, a.mw, a.stage, a.status,
         (select count(*)::int from public.application_sites s where s.application_id = a.id), a.updated_at
  from public.applications a where a.owner_id = auth.uid() order by a.updated_at desc
$$;

create or replace function public.get_application(p_id uuid) returns jsonb language sql stable as $$
  select to_jsonb(a) - 'owner_id' || jsonb_build_object('sites', coalesce((
           select jsonb_agg(jsonb_build_object('id', s.id, 'label', s.label, 'lat', s.lat, 'lon', s.lon,
                                               'bus_node', s.bus_node, 'estimate', s.estimate,
                                               'estimated_at', s.estimated_at, 'chosen', s.id = a.chosen_site_id)
                            order by s.position)
           from public.application_sites s where s.application_id = a.id), '[]'))
  from public.applications a where a.id = p_id and a.owner_id = auth.uid()
$$;

create or replace function public.delete_application(p_id uuid) returns void language sql as $$
  delete from public.applications where id = p_id and owner_id = auth.uid()
$$;

-- "reviewed by N other applicants": distinct other users with an active application that saved a site at the
-- substation in the last 365 days; only counts of 3 or more are returned
create or replace function public.site_interest(p_nodes bigint[])
returns table (bus_node bigint, applicants int)
language plpgsql stable security definer set search_path = public as $$
declare v_me uuid := public.require_user();
begin
  if cardinality(p_nodes) > 50 then raise exception 'at most 50 substations per call'; end if;
  return query
    select s.bus_node, count(distinct a.owner_id)::int
    from public.application_sites s join public.applications a on a.id = s.application_id
    where s.bus_node = any (p_nodes) and a.owner_id <> v_me and a.status <> 'archived'
      and a.updated_at > now() - interval '365 days'
    group by s.bus_node
    having count(distinct a.owner_id) >= 3;
end $$;

-- applicants who chose to be visible and are looking at the same substation; only for callers who are
-- visible themselves and saved a site there
create or replace function public.peers_at(p_node bigint)
returns table (profile_id uuid, display_name text, company text, role text)
language plpgsql stable security definer set search_path = public as $$
declare v_me uuid := public.require_user();
begin
  if not exists (select 1 from public.profiles where id = v_me and visible_to_peers) then return; end if;
  if not exists (select 1 from public.application_sites s join public.applications a on a.id = s.application_id
                 where a.owner_id = v_me and s.bus_node = p_node) then return; end if;
  return query
    select distinct p.id, p.display_name, p.company, p.role
    from public.profiles p
    join public.applications a on a.owner_id = p.id
    join public.application_sites s on s.application_id = a.id
    where s.bus_node = p_node and p.visible_to_peers and p.id <> v_me and a.status <> 'archived'
      and a.updated_at > now() - interval '365 days';
end $$;

create or replace function public.request_intro(p_to uuid, p_node bigint, p_message text default null)
returns uuid language plpgsql security definer set search_path = public as $$
declare v_me uuid := public.require_user(); v_id uuid;
begin
  if not exists (select 1 from public.peers_at(p_node) x where x.profile_id = p_to) then
    raise exception 'not an applicant open to introductions at this substation';
  end if;
  insert into public.intro_requests (from_id, to_id, bus_node, message)
  values (v_me, p_to, p_node, left(p_message, 500))
  on conflict (from_id, to_id, bus_node) do nothing
  returning id into v_id;
  if v_id is null then
    select id into v_id from public.intro_requests where from_id = v_me and to_id = p_to and bus_node = p_node;
  end if;
  return v_id;
end $$;

create or replace function public.my_intros()
returns table (id uuid, direction text, other_name text, other_company text, bus_node bigint, message text,
               status text, created_at timestamptz, other_email text)
language plpgsql stable security definer set search_path = public as $$
declare v_me uuid := public.require_user();
begin
  return query
    select r.id, case when r.from_id = v_me then 'sent' else 'received' end, p.display_name, p.company, r.bus_node,
           r.message, r.status, r.created_at,
           case when r.status = 'accepted' then u.email::text end
    from public.intro_requests r
    join public.profiles p on p.id = case when r.from_id = v_me then r.to_id else r.from_id end
    join auth.users u on u.id = p.id
    where r.from_id = v_me or r.to_id = v_me
    order by r.created_at desc;
end $$;

create or replace function public.answer_intro(p_id uuid, p_accept boolean) returns void
language plpgsql security definer set search_path = public as $$
declare v_me uuid := public.require_user();
begin
  update public.intro_requests set status = case when p_accept then 'accepted' else 'declined' end, answered_at = now()
  where id = p_id and to_id = v_me and status = 'pending';
  if not found then raise exception 'no pending request for you with this id'; end if;
end $$;

-- only signed-in users may call these
revoke execute on function public.require_user(), public.ensure_profile(), public.get_profile(),
  public.save_profile(jsonb), public.save_application(jsonb), public.list_applications(),
  public.get_application(uuid), public.delete_application(uuid), public.site_interest(bigint[]),
  public.peers_at(bigint), public.request_intro(uuid, bigint, text), public.my_intros(),
  public.answer_intro(uuid, boolean) from public, anon;
grant execute on function public.require_user(), public.ensure_profile(), public.get_profile(),
  public.save_profile(jsonb), public.save_application(jsonb), public.list_applications(),
  public.get_application(uuid), public.delete_application(uuid), public.site_interest(bigint[]),
  public.peers_at(bigint), public.request_intro(uuid, bigint, text), public.my_intros(),
  public.answer_intro(uuid, boolean) to authenticated;
