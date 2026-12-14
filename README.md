# NWS Tulsa Airport Observation Monitor

A Streamlit dashboard of ASOS/AWOS airport observations in the NWS Tulsa
County Warning Area (eastern Oklahoma and northwest Arkansas).

* Temperature, dew point, calculated RH, wind/gust, visibility, decoded
  present weather, sky cover, ceiling, flight category, altimeter with its
  3-hour change and arrow in one column, and hourly precip.
* Two sections: **TAF Airports** (TUL, RVS, ROG, XNA, FSM, FYV, BVO, MLC) and
  **Other Airports**, ordered busiest first by FAA annual operations.
* **Click a station name** → latest METARs (3 h) and the current TAF from aviationweather.gov.
* **Click a value** → history table and chart for that variable (3–48 h).
* **Click Camera** → embedded camera feed, if one is set up for that airport.

## How it works

```
aviationweather.gov ──(every 5 min, pg_cron + http in Supabase)──► asos_obs table
                                                                         │
Streamlit app ◄──────────── reads asos_latest view / asos_obs ───────────┘
      └── METAR/TAF panel asks aviationweather.gov directly
```

There is no separate collector server. `supabase/setup.sql` creates a
Postgres function, `collect_asos()`, and a `pg_cron` job that runs it every
5 minutes.

## Setup

### 1. Supabase

1. Open your Supabase project → **SQL Editor** → paste all of
   `supabase/setup.sql` → **Run**. It enables the `http` and `pg_cron`
   extensions, creates the tables, seeds the station list, schedules the job
   and does a first collection right away.
2. Check that it worked:
   ```sql
   select * from asos_collector_runs order by run_at desc limit 5;
   select station_id, obs_time, raw_ob from asos_latest order by station_id;
   ```
3. Turn off the old Disney/AccuWeather job if it still exists:
   ```sql
   select jobid, jobname, command from cron.job;
   select cron.unschedule(<jobid of the old job>);
   -- optional, once you no longer need it:
   -- drop table public.observations;
   ```

**Already ran an earlier setup.sql?** Run `supabase/update_sections.sql` once
instead. It regroups the stations into the two sections and removes three
sites that don't report.

### 2. Streamlit secrets

In Streamlit Community Cloud → app → **Settings → Secrets**:

```toml
SUPABASE_URL = "https://<your-project>.supabase.co"
SUPABASE_KEY = "<anon public key>"
```

`ACCUWEATHER_API_KEY` is no longer used and can be removed. The anon key can
only read: row-level security allows `select`, and the collector function
can't be called from the API.

### 3. Push to GitHub

Replace the repo contents with this folder. Streamlit Cloud redeploys on push.

## Managing stations

The station list lives in the `asos_stations` table, so you can change it
in the Supabase **Table Editor** without redeploying.

* **Add a site:** insert a row (`station_id` such as `KXYZ`, `name`, `region`, `sort_order`).
* **Hide a site:** set `active = false`.
* **Sections:** the `region` text controls which table a site shows in
  (`TAF Airports` or `Other Airports`). `sort_order` sets the order, and
  sections are ordered by their lowest `sort_order`.
* **Missing sites:** any active site with no report in 3 hours is listed under
  "Not reporting" at the bottom of the page. To list every reporting site in the
  area that isn't in the table yet, run:
  ```sql
  select * from discover_asos();
  ```

## Cameras

Set these columns on a station row:

| camera_kind | camera_url is… | shown as |
|---|---|---|
| `image`   | a direct link to a JPG/PNG that the camera overwrites | image, reloaded every minute |
| `iframe`  | a web page | embedded page (some sites block embedding, so a direct link is shown too) |
| `youtube` | a YouTube live-stream URL | video player |
| `link`    | any page | an "Open camera" button |

`camera_label` is an optional title. The Camera panel always links to
Windy's webcam map around the airport and to FAA WeatherCams, to help you find
feeds.

## Pressure tendency

The `Altimeter/3 Hr Change (inHg)` column shows e.g. `30.01 ↓ -0.05`: the
current altimeter minus the report closest to 3 hours earlier
(from stored history): ↑ rising, ↓ falling, → steady (±0.01 inHg),
⇈/⇊ rising/falling rapidly (≥0.06 inHg within an hour, or PRESRR/PRESFR in
remarks). For the first 3 hours after setup, the METAR 5appp group is used
when the station includes it.

## Files

| file | purpose |
|---|---|
| `app.py` | Streamlit page |
| `obs_utils.py` | RH, weather decoding, sky/ceiling/flight category, tendency, TAF formatting |
| `supabase/setup.sql` | tables, collector function, cron job, view, permissions |
| `supabase/update_sections.sql` | one-time update for a database set up with the earlier version |

Observations are kept for 14 days; collector run logs for 2 days.
