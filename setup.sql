-- =====================================================================
-- NWS Tulsa (TSA) CWA ASOS/AWOS Observation Monitor — Supabase setup
-- =====================================================================
-- Run this whole file once in the Supabase SQL Editor.
-- It is safe to re-run: it creates objects if missing and replaces
-- functions/views, without deleting collected observations.
--
-- What it builds:
--   asos_stations        station list (edit in the Table Editor)
--   asos_obs             every METAR/SPECI collected (kept 14 days)
--   asos_collector_runs  one row per collector run (kept 2 days)
--   asos_latest          view: newest ob per station + altimeter
--                        ~1 h and ~3 h earlier (for pressure tendency)
--   collect_asos()       pulls METARs from aviationweather.gov
--   discover_asos()      lists reporting sites in a box that are
--                        not yet in asos_stations
--   pg_cron job          runs collect_asos() every 5 minutes
-- =====================================================================

create extension if not exists http with schema extensions;
create extension if not exists pg_cron;

-- ---------------------------------------------------------------------
-- Stations
-- ---------------------------------------------------------------------
create table if not exists public.asos_stations (
    station_id   text primary key,          -- ICAO id, e.g. KTUL
    name         text not null,
    county       text,
    state        text,
    region       text not null,              -- table grouping on the site
    sort_order   int  not null default 100,  -- order within/among regions
    camera_url   text,                       -- optional camera feed
    camera_kind  text check (camera_kind in ('image','iframe','youtube','link')),
    camera_label text,
    active       boolean not null default true
);

-- Seed list. ON CONFLICT DO NOTHING so your later edits are kept.
-- Sites that never report simply show up under "Not reporting" in the
-- app; use discover_asos() (bottom of this file) to find any missed.
insert into public.asos_stations (station_id, name, county, state, region, sort_order) values
  -- Northeast Oklahoma
  ('KTUL','Tulsa International',               'Tulsa',     'OK','Northeast Oklahoma', 10),
  ('KRVS','Tulsa Riverside (Jenks)',           'Tulsa',     'OK','Northeast Oklahoma', 11),
  ('KBVO','Bartlesville Municipal',            'Washington','OK','Northeast Oklahoma', 12),
  ('KGCM','Claremore Regional',                'Rogers',    'OK','Northeast Oklahoma', 13),
  ('KH71','Pryor (MidAmerica Industrial)',     'Mayes',     'OK','Northeast Oklahoma', 14),
  ('KMIO','Miami Regional',                    'Ottawa',    'OK','Northeast Oklahoma', 15),
  ('KGMJ','Grove Regional',                    'Delaware',  'OK','Northeast Oklahoma', 16),
  ('K1K8','South Grand Lake (Ketchum)',        null,        'OK','Northeast Oklahoma', 17),
  ('KH76','Pawhuska Municipal',                'Osage',     'OK','Northeast Oklahoma', 18),
  ('KOKM','Okmulgee Regional',                 'Okmulgee',  'OK','Northeast Oklahoma', 19),
  ('KMKO','Muskogee (Davis Field)',            'Muskogee',  'OK','Northeast Oklahoma', 20),
  ('KTQH','Tahlequah Municipal',               'Cherokee',  'OK','Northeast Oklahoma', 21),
  -- Southeast Oklahoma
  ('KMLC','McAlester Regional',                'Pittsburg', 'OK','Southeast Oklahoma', 30),
  ('KJSV','Sallisaw Municipal',                'Sequoyah',  'OK','Southeast Oklahoma', 31),
  ('KRKR','Poteau (Robert S. Kerr)',           'Le Flore',  'OK','Southeast Oklahoma', 32),
  ('KGZL','Stigler Regional',                  'Haskell',   'OK','Southeast Oklahoma', 33),
  ('KF08','Eufaula Municipal',                 'McIntosh',  'OK','Southeast Oklahoma', 34),
  ('KHHW','Hugo (Stan Stamper)',               'Choctaw',   'OK','Southeast Oklahoma', 35),
  -- Northwest Arkansas
  ('KXNA','Northwest Arkansas National',       'Benton',    'AR','Northwest Arkansas', 50),
  ('KFYV','Fayetteville (Drake Field)',        'Washington','AR','Northwest Arkansas', 51),
  ('KASG','Springdale Municipal',              'Washington','AR','Northwest Arkansas', 52),
  ('KROG','Rogers Executive',                  'Benton',    'AR','Northwest Arkansas', 53),
  ('KVBT','Bentonville (Thaden Field)',        'Benton',    'AR','Northwest Arkansas', 54),
  ('KSLG','Siloam Springs (Smith Field)',      'Benton',    'AR','Northwest Arkansas', 55),
  -- West-Central Arkansas
  ('KFSM','Fort Smith Regional',               'Sebastian', 'AR','West-Central Arkansas', 70),
  ('KOZC','Ozark-Franklin County',             'Franklin',  'AR','West-Central Arkansas', 71)
on conflict (station_id) do nothing;

-- ---------------------------------------------------------------------
-- Observations
-- ---------------------------------------------------------------------
create table if not exists public.asos_obs (
    station_id    text        not null,
    obs_time      timestamptz not null,
    report_type   text,                 -- METAR / SPECI
    raw_ob        text,
    temp_c        numeric,
    dewp_c        numeric,
    wdir          text,                 -- degrees as text, or 'VRB'
    wspd_kt       int,
    wgst_kt       int,
    visib_mi      numeric,
    wx_string     text,
    altim_inhg    numeric,
    slp_mb        numeric,
    pres_tend_mb  numeric,              -- 3-h tendency from 5appp group, if sent
    precip_in     numeric,              -- hourly precip (P group), if sent
    clouds        jsonb,
    site_name     text,
    lat           numeric,
    lon           numeric,
    elev_m        numeric,
    inserted_at   timestamptz not null default now(),
    updated_at    timestamptz not null default now(),
    primary key (station_id, obs_time)
);
create index if not exists asos_obs_time_idx on public.asos_obs (obs_time);

create table if not exists public.asos_collector_runs (
    run_at   timestamptz not null default now(),
    ok       boolean     not null,
    n_rows   int,
    message  text
);
create index if not exists asos_collector_runs_idx on public.asos_collector_runs (run_at desc);

-- ---------------------------------------------------------------------
-- Helpers
-- ---------------------------------------------------------------------
-- Visibility from the API can be a number or text like '10+', '1/2',
-- '1 1/2', 'M1/4'. Return statute miles as numeric.
create or replace function public.parse_vis(v text)
returns numeric language plpgsql immutable as $$
declare
    s text := upper(trim(coalesce(v, '')));
    m text[];
begin
    s := replace(replace(replace(s, 'SM', ''), '+', ''), 'P', '');
    s := replace(s, 'M', '');
    if s = '' then return null; end if;
    if s ~ '^\d+(\.\d+)?$' then return s::numeric; end if;
    m := regexp_match(s, '^(\d+)\s+(\d+)/(\d+)$');
    if m is not null then return m[1]::numeric + m[2]::numeric / m[3]::numeric; end if;
    m := regexp_match(s, '^(\d+)/(\d+)$');
    if m is not null then return m[1]::numeric / m[2]::numeric; end if;
    return null;
end $$;

-- Fetch a URL with a User-Agent and timeout. Returns null on failure.
create or replace function public._awc_get(url text)
returns jsonb language plpgsql security definer
set search_path = public, extensions as $$
declare
    resp extensions.http_response;
begin
    perform extensions.http_set_curlopt('CURLOPT_TIMEOUT', '25');
    select * into resp from extensions.http((
        'GET', url,
        array[extensions.http_header('User-Agent', 'tsa-observation-monitor (supabase pg_cron)')],
        null, null
    )::extensions.http_request);
    if resp.status = 204 or coalesce(resp.content, '') = '' then
        return '[]'::jsonb;
    end if;
    if resp.status <> 200 then
        raise exception 'aviationweather.gov returned HTTP %', resp.status;
    end if;
    return resp.content::jsonb;
end $$;

-- ---------------------------------------------------------------------
-- Collector
-- ---------------------------------------------------------------------
create or replace function public.collect_asos()
returns int language plpgsql security definer
set search_path = public, extensions as $$
declare
    ids  text;
    data jsonb;
    n    int := 0;
begin
    select string_agg(station_id, ',' order by station_id) into ids
    from public.asos_stations where active;

    if ids is null then
        insert into public.asos_collector_runs (ok, n_rows, message) values (true, 0, 'no active stations');
        return 0;
    end if;

    begin
        -- hours=3 back-fills anything a missed run skipped
        data := public._awc_get(
            'https://aviationweather.gov/api/data/metar?format=json&hours=3&ids=' || ids);
    exception when others then
        insert into public.asos_collector_runs (ok, n_rows, message) values (false, 0, sqlerrm);
        return 0;
    end;

    with src as (
        select e,
               e->>'rawOb' as raw
        from jsonb_array_elements(coalesce(data, '[]'::jsonb)) e
        where e ? 'icaoId'
    ), parsed as (
        select
            e->>'icaoId' as station_id,
            coalesce(to_timestamp(nullif(e->>'obsTime','')::bigint),
                     nullif(e->>'reportTime','')::timestamptz) as obs_time,
            coalesce(e->>'metarType', case when raw like 'SPECI%' then 'SPECI' else 'METAR' end) as report_type,
            raw as raw_ob,
            nullif(e->>'temp','')::numeric as temp_c,
            nullif(e->>'dewp','')::numeric as dewp_c,
            nullif(e->>'wdir','') as wdir,
            round(nullif(e->>'wspd','')::numeric)::int as wspd_kt,
            round(nullif(e->>'wgst','')::numeric)::int as wgst_kt,
            round(public.parse_vis(e->>'visib'), 2) as visib_mi,
            nullif(e->>'wxString','') as wx_string,
            -- altimeter: exact value from the A-group in the raw METAR when
            -- present; otherwise the API field (hPa in the current API).
            round(coalesce(
                (substring(raw from '\sA(\d{4})(?:\s|$)'))::numeric / 100,
                case when nullif(e->>'altim','')::numeric > 100
                     then round(nullif(e->>'altim','')::numeric * 0.0295300, 2)
                     else nullif(e->>'altim','')::numeric end
            ), 2) as altim_inhg,
            nullif(e->>'slp','')::numeric as slp_mb,
            nullif(e->>'presTend','')::numeric as pres_tend_mb,
            nullif(e->>'precip','')::numeric as precip_in,
            e->'clouds' as clouds,
            e->>'name' as site_name,
            nullif(e->>'lat','')::numeric as lat,
            nullif(e->>'lon','')::numeric as lon,
            nullif(e->>'elev','')::numeric as elev_m
        from src
    )
    insert into public.asos_obs as o (
        station_id, obs_time, report_type, raw_ob, temp_c, dewp_c, wdir, wspd_kt,
        wgst_kt, visib_mi, wx_string, altim_inhg, slp_mb, pres_tend_mb, precip_in,
        clouds, site_name, lat, lon, elev_m)
    select distinct on (station_id, obs_time)
        station_id, obs_time, report_type, raw_ob, temp_c, dewp_c, wdir, wspd_kt,
        wgst_kt, visib_mi, wx_string, altim_inhg, slp_mb, pres_tend_mb, precip_in,
        clouds, site_name, lat, lon, elev_m
    from parsed
    where station_id is not null and obs_time is not null
    order by station_id, obs_time
    on conflict (station_id, obs_time) do update set
        report_type  = excluded.report_type,
        raw_ob       = excluded.raw_ob,
        temp_c       = excluded.temp_c,
        dewp_c       = excluded.dewp_c,
        wdir         = excluded.wdir,
        wspd_kt      = excluded.wspd_kt,
        wgst_kt      = excluded.wgst_kt,
        visib_mi     = excluded.visib_mi,
        wx_string    = excluded.wx_string,
        altim_inhg   = excluded.altim_inhg,
        slp_mb       = excluded.slp_mb,
        pres_tend_mb = excluded.pres_tend_mb,
        precip_in    = excluded.precip_in,
        clouds       = excluded.clouds,
        updated_at   = now()
    where o.raw_ob is distinct from excluded.raw_ob;   -- only corrected obs (COR)

    get diagnostics n = row_count;

    delete from public.asos_obs            where obs_time < now() - interval '14 days';
    delete from public.asos_collector_runs where run_at   < now() - interval '2 days';

    insert into public.asos_collector_runs (ok, n_rows, message)
    values (true, n, jsonb_array_length(coalesce(data, '[]'::jsonb)) || ' obs returned');
    return n;
end $$;

-- ---------------------------------------------------------------------
-- Latest ob per station, with altimeter ~1 h and ~3 h before it
-- ---------------------------------------------------------------------
create or replace view public.asos_latest with (security_invoker = on) as
with latest as (
    select distinct on (station_id) *
    from public.asos_obs
    where obs_time > now() - interval '1 day'
    order by station_id, obs_time desc
)
select l.*,
       p1.altim_inhg as altim_1h_inhg,
       p1.obs_time   as altim_1h_time,
       p3.altim_inhg as altim_3h_inhg,
       p3.obs_time   as altim_3h_time
from latest l
left join lateral (
    select x.altim_inhg, x.obs_time
    from public.asos_obs x
    where x.station_id = l.station_id
      and x.altim_inhg is not null
      and x.obs_time between l.obs_time - interval '75 minutes'
                         and l.obs_time - interval '45 minutes'
    order by abs(extract(epoch from (x.obs_time - (l.obs_time - interval '1 hour'))))
    limit 1
) p1 on true
left join lateral (
    select x.altim_inhg, x.obs_time
    from public.asos_obs x
    where x.station_id = l.station_id
      and x.altim_inhg is not null
      and x.obs_time between l.obs_time - interval '3 hours 20 minutes'
                         and l.obs_time - interval '2 hours 40 minutes'
    order by abs(extract(epoch from (x.obs_time - (l.obs_time - interval '3 hours'))))
    limit 1
) p3 on true;

-- ---------------------------------------------------------------------
-- Discovery helper: reporting sites inside a lat/lon box that are not
-- in asos_stations yet. Default box roughly covers the TSA CWA (it also
-- catches some sites just outside it, so check the county).
--   select * from public.discover_asos();
-- ---------------------------------------------------------------------
create or replace function public.discover_asos(
    min_lat numeric default 33.8, min_lon numeric default -97.0,
    max_lat numeric default 37.05, max_lon numeric default -93.25)
returns table (station_id text, site_name text, lat numeric, lon numeric, raw_ob text)
language plpgsql security definer set search_path = public, extensions as $$
declare
    data jsonb;
begin
    data := public._awc_get(format(
        'https://aviationweather.gov/api/data/metar?format=json&bbox=%s,%s,%s,%s',
        min_lat, min_lon, max_lat, max_lon));
    return query
    select e->>'icaoId', e->>'name', (e->>'lat')::numeric, (e->>'lon')::numeric, e->>'rawOb'
    from jsonb_array_elements(data) e
    where not exists (select 1 from public.asos_stations s where s.station_id = e->>'icaoId')
    order by 1;
end $$;

-- ---------------------------------------------------------------------
-- Security: the Streamlit app (anon key) can only read.
-- ---------------------------------------------------------------------
alter table public.asos_stations       enable row level security;
alter table public.asos_obs            enable row level security;
alter table public.asos_collector_runs enable row level security;

drop policy if exists "read stations" on public.asos_stations;
create policy "read stations" on public.asos_stations for select to anon, authenticated using (true);
drop policy if exists "read obs" on public.asos_obs;
create policy "read obs" on public.asos_obs for select to anon, authenticated using (true);
drop policy if exists "read runs" on public.asos_collector_runs;
create policy "read runs" on public.asos_collector_runs for select to anon, authenticated using (true);

grant select on public.asos_stations, public.asos_obs, public.asos_collector_runs, public.asos_latest
    to anon, authenticated;

revoke all on function public.collect_asos()  from public, anon, authenticated;
revoke all on function public._awc_get(text)  from public, anon, authenticated;
revoke all on function public.discover_asos(numeric, numeric, numeric, numeric) from public, anon, authenticated;

-- ---------------------------------------------------------------------
-- Schedule: every 5 minutes
-- ---------------------------------------------------------------------
select cron.unschedule(jobid) from cron.job where jobname = 'collect-asos-obs';
select cron.schedule('collect-asos-obs', '*/5 * * * *', $$select public.collect_asos();$$);

-- Fill the table right away instead of waiting for the first cron tick.
select public.collect_asos();
