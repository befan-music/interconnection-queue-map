-- Interconnection Headroom Atlas: the intelligence report (how many others are applying where you are).
--
-- Needs 20261130000000_applications.sql. Run in the Supabase SQL editor, or `supabase db push`. Safe to re-run.
--
-- intel_report() covers the caller's applications that have at least one location (archived ones left out).
-- For every location it counts the *other* users applying near it, from all users' applications. It returns
-- counts only, never who, and every count only from 3 up (null below), like site_interest:
--   sub      other users with a location at the same substation (bus_node)
--   area     other users with a location within the application's radius of this location
--   gen/load the same split by what they apply for (tech 'Large load' = load, anything else = generation),
--            returned only when both parts are 3 or more, so neither can be worked out by subtraction
--   new_30d  of those, users who first saved a location there in the last 30 days
-- "Applying" = an application with status screening or filed, updated in the last 365 days.
-- totals counts each other user once across all of the caller's locations.

create or replace function public.intel_k(n bigint) returns int language sql immutable as $$
  select case when n >= 3 then n::int end $$;

create or replace function public.intel_counts(n bigint, gen bigint, load bigint, fresh bigint) returns jsonb
language sql immutable as $$
  select jsonb_build_object('all', public.intel_k(n),
    'gen',  case when gen >= 3 and load >= 3 then gen::int end,
    'load', case when gen >= 3 and load >= 3 then load::int end,
    'new_30d', public.intel_k(fresh)) $$;

create or replace function public.intel_report() returns jsonb
language plpgsql stable security definer set search_path = public as $$
declare v_me uuid := public.require_user(); v_out jsonb;
begin
  with mine as (
    select a.radius_mi, s.id as site_id, s.lat, s.lon, s.bus_node
    from applications a join application_sites s on s.application_id = a.id
    where a.owner_id = v_me and a.status <> 'archived'
  ), others as (
    select a.owner_id, a.tech = 'Large load' as is_load, s.lat, s.lon, s.bus_node, s.created_at
    from applications a join application_sites s on s.application_id = a.id
    where a.owner_id <> v_me and a.status in ('screening', 'filed') and a.updated_at > now() - interval '365 days'
  ), pairs as (   -- my location x another user's location: same substation, or close enough to test the radius
    select m.site_id, o.owner_id, o.is_load, o.created_at,
           coalesce(o.bus_node = m.bus_node, false) as same_sub,
           o.lat between m.lat - m.radius_mi / 69.0 and m.lat + m.radius_mi / 69.0
             and 2 * 3958.8 * asin(least(1, sqrt(power(sin(radians(o.lat - m.lat) / 2), 2)
               + cos(radians(m.lat)) * cos(radians(o.lat)) * power(sin(radians(o.lon - m.lon) / 2), 2)))) <= m.radius_mi as in_area
    from mine m join others o
      on o.bus_node = m.bus_node or o.lat between m.lat - m.radius_mi / 69.0 and m.lat + m.radius_mi / 69.0
  ), po as (      -- one row per (my location, other user)
    select site_id, owner_id,
           bool_or(same_sub) as sub, bool_or(same_sub and not is_load) as sub_gen, bool_or(same_sub and is_load) as sub_load,
           min(created_at) filter (where same_sub) as sub_first,
           bool_or(in_area) as area, bool_or(in_area and not is_load) as area_gen, bool_or(in_area and is_load) as area_load,
           min(created_at) filter (where in_area) as area_first
    from pairs group by site_id, owner_id
  ), ps as (      -- one row per location of mine
    select site_id,
           public.intel_counts(count(*) filter (where sub), count(*) filter (where sub_gen), count(*) filter (where sub_load),
                               count(*) filter (where sub_first > now() - interval '30 days')) as sub,
           public.intel_counts(count(*) filter (where area), count(*) filter (where area_gen), count(*) filter (where area_load),
                               count(*) filter (where area_first > now() - interval '30 days')) as area
    from po group by site_id
  ), tot as (     -- each other user once, across all my locations
    select count(*) filter (where s) as sub_n, count(*) filter (where a) as area_n,
           count(*) filter (where f > now() - interval '30 days') as new_n
    from (select owner_id, bool_or(sub) as s, bool_or(area) as a,
                 min(least(sub_first, area_first)) as f
          from po where sub or area group by owner_id) u
  )
  select jsonb_build_object(
    'generated_at', now(), 'k_min', 3,
    'totals', (select jsonb_build_object('sub', public.intel_k(sub_n), 'area', public.intel_k(area_n), 'new_30d', public.intel_k(new_n)) from tot),
    'apps', coalesce((
      select jsonb_agg(jsonb_build_object('id', a.id, 'name', a.name, 'tech', a.tech, 'mw', a.mw, 'stage', a.stage,
               'status', a.status, 'radius_mi', a.radius_mi, 'updated_at', a.updated_at,
               'sites', (select jsonb_agg(jsonb_build_object('id', s.id, 'label', s.label, 'lat', s.lat, 'lon', s.lon,
                                            'bus_node', s.bus_node, 'chosen', s.id = a.chosen_site_id,
                                            'sub', coalesce(ps.sub, public.intel_counts(0, 0, 0, 0)),
                                            'area', coalesce(ps.area, public.intel_counts(0, 0, 0, 0)))
                                          order by s.position)
                         from application_sites s left join ps on ps.site_id = s.id
                         where s.application_id = a.id))
             order by a.updated_at desc)
      from applications a
      where a.owner_id = v_me and a.status <> 'archived'
        and exists (select 1 from application_sites s where s.application_id = a.id)), '[]'))
  into v_out;
  return v_out;
end $$;

revoke execute on function public.intel_report(), public.intel_k(bigint), public.intel_counts(bigint, bigint, bigint, bigint)
  from public, anon;
grant execute on function public.intel_report() to authenticated;
