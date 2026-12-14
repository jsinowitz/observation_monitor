"""NWS Tulsa CWA — ASOS/AWOS airport observation monitor.

Data flow
---------
Supabase pg_cron runs public.collect_asos() every 5 minutes (see
supabase/setup.sql). It pulls METARs from aviationweather.gov into the
asos_obs table. This app only reads from Supabase, except for the
METAR/TAF panel, which asks aviationweather.gov directly so the TAF is
always the current one.

Click a cell in a table:
  * station name   -> latest METARs + TAF
  * Camera         -> embedded camera feed (or links to find one)
  * any variable   -> history table + chart for that variable
"""
import html
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st
import streamlit.components.v1 as components
from streamlit_autorefresh import st_autorefresh
from supabase import create_client

import obs_utils as U

st.set_page_config(page_title="NWS Tulsa ASOS Monitor", page_icon="✈️", layout="wide")
st_autorefresh(interval=60_000, key="datarefresh")  # re-read Supabase every 60 s

AWC_API = "https://aviationweather.gov/api/data"
HTTP_HEADERS = {"User-Agent": "tsa-observation-monitor (streamlit)"}
# Page sections. TAF airports are always listed in this order; every other
# active station goes under "Other Airports", ordered by sort_order in Supabase.
TAF_AIRPORTS = ["KTUL", "KRVS", "KROG", "KXNA", "KFSM", "KFYV", "KBVO", "KMLC"]
SECTIONS = ["TAF Airports", "Other Airports"]

STALE_MINUTES = 75          # age shown in red after this
NOT_REPORTING_HOURS = 3     # rows older than this move to "Not reporting"

COLUMNS = [
    "Site", "Obs Time (CT)", "Age (min)", "Type", "Cat",
    "Temp (°F)", "Dew Pt (°F)", "RH (%)",
    "Wind Dir", "Wind (kt)", "Gust (kt)", "Vis (mi)",
    "Weather", "Sky", "Ceiling (ft)",
    "Press/3 Hr Δ (inHg)", "1h Pcp (in)",
    "Camera",
]
NUMBER_FORMATS = {
    "Temp (°F)": "{:.0f}", "Dew Pt (°F)": "{:.0f}", "RH (%)": "{:.0f}",
    "Ceiling (ft)": "{:,.0f}", "1h Pcp (in)": "{:.2f}", "Age (min)": "{:.0f}",
}


# ---------------------------------------------------------------------------
# Data access
# ---------------------------------------------------------------------------

@st.cache_resource
def get_supabase():
    return create_client(st.secrets["SUPABASE_URL"].strip(), st.secrets["SUPABASE_KEY"].strip())


sb = get_supabase()

@st.cache_data(ttl=300, show_spinner=False)
def load_stations():
    rows = (sb.table("asos_stations").select("*").eq("active", True)
            .order("sort_order").execute().data) or []
    return records_df(rows)


@st.cache_data(ttl=55, show_spinner=False)
def load_latest():
    rows = sb.table("asos_latest").select("*").execute().data or []
    return records_df(rows)
 
def records_df(rows):
    """DataFrame whose blank cells are None. pandas 3 would otherwise turn a
    missing text value into NaN, which counts as True in `if value:` checks."""
    df = pd.DataFrame(rows)
    return df.astype(object).where(df.notna(), None)


@st.cache_data(ttl=300, show_spinner=False)
def load_stations():
    rows = (sb.table("asos_stations").select("*").eq("active", True)
            .order("sort_order").execute().data) or []
    return records_df(rows)


@st.cache_data(ttl=55, show_spinner=False)
def load_latest():
    rows = sb.table("asos_latest").select("*").execute().data or []
    return records_df(rows)

@st.cache_data(ttl=55, show_spinner=False)
def load_last_run():
    rows = (sb.table("asos_collector_runs").select("*")
            .order("run_at", desc=True).limit(1).execute().data)
    return rows[0] if rows else None


@st.cache_data(ttl=120, show_spinner=False)
def load_history(station_id, hours):
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    rows = (sb.table("asos_obs")
            .select("obs_time,report_type,raw_ob,temp_c,dewp_c,wdir,wspd_kt,wgst_kt,"
                    "visib_mi,wx_string,altim_inhg,precip_in")
            .eq("station_id", station_id).gte("obs_time", cutoff)
            .order("obs_time").limit(1000).execute().data) or []
    return rows


@st.cache_data(ttl=120, show_spinner=False)
def awc_text(product, station_id, hours=None):
    """Raw METAR/TAF text straight from aviationweather.gov."""
    params = {"ids": station_id, "format": "raw"}
    if hours:
        params["hours"] = hours
    r = requests.get(f"{AWC_API}/{product}", params=params, headers=HTTP_HEADERS, timeout=15)
    if r.status_code == 204:
        return ""
    r.raise_for_status()
    return r.text.strip()


# ---------------------------------------------------------------------------
# Derived values
# ---------------------------------------------------------------------------

def derive(rec):
    """One DB row -> dict of display/plot values."""
    raw = rec.get("raw_ob") or ""
    cig = U.ceiling_ft(raw)
    vis = U._num(rec.get("visib_mi"))
    tend_label, tend_change, tend_dir = U.pressure_tendency(
        rec.get("altim_inhg"), rec.get("altim_3h_inhg"), rec.get("altim_1h_inhg"),
        rec.get("pres_tend_mb"), raw)
    wdir = rec.get("wdir")
    return {
        "obs_time": U.parse_ts(rec.get("obs_time")),
        "type": rec.get("report_type") or "",
        "raw": raw,
        "temp_f": U.c_to_f(rec.get("temp_c")),
        "dewp_f": U.c_to_f(rec.get("dewp_c")),
        "rh": U.relative_humidity(rec.get("temp_c"), rec.get("dewp_c")),
        "wdir": U.fmt_wind_dir(wdir),
        "wdir_deg": U._num(wdir),
        "wspd": U._num(rec.get("wspd_kt")),
        "wgst": U._num(rec.get("wgst_kt")),
        "vis": vis,
        "wx": U.decode_wx(rec.get("wx_string")),
        "wx_code": rec.get("wx_string") or "",
        "sky": U.sky_text(raw),
        "ceiling": cig,
        "cat": U.flight_category(cig, vis),
        "altim": U._num(rec.get("altim_inhg")),
        "tend_label": tend_label,
        "tend_change": tend_change,
        "tend_dir": tend_dir,
        "precip": U._num(rec.get("precip_in")),
    }


def table_row(meta, d):
    return {
        "Site": f"{meta['station_id']} · {meta['name']}",
        "Obs Time (CT)": U.fmt_ct(d["obs_time"]),
        "Age (min)": U.age_minutes(d["obs_time"]),
        "Type": d["type"],
        "Cat": d["cat"],
        "Temp (°F)": d["temp_f"],
        "Dew Pt (°F)": d["dewp_f"],
        "RH (%)": d["rh"],
        "Wind Dir": d["wdir"],
        "Wind (kt)": U.fmt_wind_speed(d["wspd"]),
        "Gust (kt)": U.fmt_gust(d["wgst"]),
        "Vis (mi)": U.fmt_vis(d["vis"]),
        "Weather": d["wx"],
        "Sky": d["sky"],
        "Ceiling (ft)": d["ceiling"],
        "Press/3 Hr Δ (inHg)": U.altimeter_with_change(d["altim"], d["tend_label"]),
        "1h Pcp (in)": d["precip"],
        "Camera": "📷 View" if meta.get("camera_url") else "🔎 Find",
    }


# ---------------------------------------------------------------------------
# Table styling
# ---------------------------------------------------------------------------

def _style_cat(v):
    c = U.FLIGHT_CAT_COLORS.get(v)
    return f"background-color: {c}; color: white; font-weight: 600;" if c else ""


def _style_age(v):
    try:
        return "color: #ff5252; font-weight: 700;" if v is not None and float(v) > STALE_MINUTES else ""
    except (TypeError, ValueError):
        return ""


def _style_tend(v):
    if not isinstance(v, str) or not v:
        return ""
    if "⇈" in v:
        return f"color: {U.TENDENCY_COLORS['rising rapidly']}; font-weight: 700;"
    if "⇊" in v:
        return f"color: {U.TENDENCY_COLORS['falling rapidly']}; font-weight: 700;"
    if "↑" in v:
        return f"color: {U.TENDENCY_COLORS['rising']};"
    if "↓" in v:
        return f"color: {U.TENDENCY_COLORS['falling']};"
    return ""


def _style_wx(v):
    if not isinstance(v, str) or not v:
        return ""
    if "Thunderstorm" in v or "Funnel" in v or "Tornado" in v or "Squall" in v:
        return "color: #ffb300; font-weight: 700;"
    if any(k in v for k in ("Freezing", "Snow", "Ice", "Hail")):
        return "color: #4fc3f7; font-weight: 700;"
    if any(k in v for k in ("Rain", "Drizzle")):
        return "color: #66bb6a; font-weight: 600;"
    return "font-weight: 600;"


def style_table(df):
    fmt = {k: v for k, v in NUMBER_FORMATS.items() if k in df.columns}
    return (df.style
            .format(fmt, na_rep="")
            .map(_style_cat, subset=["Cat"])
            .map(_style_age, subset=["Age (min)"])
            .map(_style_tend, subset=["Press/3 Hr Δ (inHg)"])
            .map(_style_wx, subset=["Weather"]))


WX_CHAR_PX = 7.4       # approx. width of one character in the table font
WX_MAX_PX = 380        # beyond this the Weather text goes to a second line
ONE_LINE_ROW_PX = 35
TWO_LINE_ROW_PX = 54


def weather_layout(texts):
    """Column width (px) and row height for the Weather column, from the
    longest text currently in the table."""
    longest = max((len(t) for t in texts if isinstance(t, str)), default=0)
    needed = int(longest * WX_CHAR_PX) + 28
    width = max(90, min(needed, WX_MAX_PX))
    row_height = TWO_LINE_ROW_PX if needed > WX_MAX_PX else ONE_LINE_ROW_PX
    return width, row_height


# ---------------------------------------------------------------------------
# Detail panels
# ---------------------------------------------------------------------------

def close_button(key):
    if st.button("✕ Close", key=f"close_{key}"):
        st.session_state.active = None
        st.rerun()


def render_site_panel(meta, latest):
    sid = meta["station_id"]
    with st.container(border=True):
        top_l, top_r = st.columns([6, 1])
        loc = ", ".join(x for x in [meta.get("county") and f"{meta['county']} Co.", meta.get("state")] if x)
        top_l.subheader(f"{sid} — {meta['name']}")
        if loc:
            top_l.caption(loc)
        with top_r:
            close_button(f"site_{sid}")

        left, right = st.columns(2)
        with left:
            st.markdown("**METARs — last 3 hours** (newest first)")
            try:
                txt = awc_text("metar", sid, hours=3)
                st.code(txt or "No METARs in the last 3 hours.", language=None, wrap_lines=True)
            except Exception as e:  # noqa: BLE001
                st.warning(f"Could not reach aviationweather.gov ({e}). Latest stored METAR:")
                st.code(latest.get("raw_ob") or "—", language=None, wrap_lines=True)
        with right:
            st.markdown("**TAF**")
            try:
                taf = awc_text("taf", sid)
                if taf:
                    st.code(U.format_taf(taf), language=None, wrap_lines=True)
                else:
                    st.info(f"No TAF is issued for {sid}.")
            except Exception as e:  # noqa: BLE001
                st.warning(f"Could not get the TAF from aviationweather.gov ({e}).")

        st.markdown(
            f"[METAR on aviationweather.gov](https://aviationweather.gov/data/metar/?ids={sid}&hours=12) · "
            f"[TAF on aviationweather.gov](https://aviationweather.gov/data/taf/?ids={sid})"
        )


def render_hls_player(url):
    """Live video (.m3u8) player. Uses hls.js; Safari plays HLS natively."""
    safe = html.escape(url, quote=True)
    components.html(f"""
<div style="font-family:sans-serif">
  <video id="cam" controls autoplay muted playsinline
         style="width:100%;max-height:520px;background:#000;border-radius:6px"></video>
  <div id="msg" style="color:#ffb74d;font-size:13px;margin-top:6px"></div>
</div>
<script src="https://cdn.jsdelivr.net/npm/hls.js@1"></script>
<script>
  const src = "{safe}";
  const v = document.getElementById("cam");
  const msg = document.getElementById("msg");
  function fail() {{
    msg.innerHTML = 'The live stream did not load here. <a href="' + src +
      '" target="_blank" style="color:#90caf9">Open the stream directly</a>.';
  }}
  if (window.Hls && Hls.isSupported()) {{
    const hls = new Hls({{liveSyncDurationCount: 3}});
    hls.on(Hls.Events.ERROR, (e, d) => {{ if (d.fatal) fail(); }});
    hls.loadSource(src);
    hls.attachMedia(v);
  }} else if (v.canPlayType("application/vnd.apple.mpegurl")) {{
    v.src = src;
    v.addEventListener("error", fail);
  }} else {{
    fail();
  }}
</script>
""", height=580)


def render_camera_panel(meta, latest):
    sid = meta["station_id"]
    url, kind = meta.get("camera_url"), (meta.get("camera_kind") or "image")
    lat, lon = U._num(latest.get("lat")), U._num(latest.get("lon"))
    with st.container(border=True):
        top_l, top_r = st.columns([6, 1])
        top_l.subheader(f"📷 {sid} — {meta.get('camera_label') or meta['name']}")
        with top_r:
            close_button(f"cam_{sid}")

        if url:
            if kind == "image":
                bust = f"{'&' if '?' in url else '?'}_ts={int(time.time() // 60)}"
                img = html.escape(url + bust, quote=True)
                components.html(
                    f'<img src="{img}" style="width:100%;border-radius:6px" '
                    'onerror="this.replaceWith(Object.assign(document.createElement(\'div\'),'
                    '{textContent:\'This camera image is not available right now.\','
                    'style:\'color:#ffb74d;font-family:sans-serif\'}))">',
                    height=460)
                st.caption("Still image, reloaded every minute with the page")
            elif kind == "iframe":
                components.iframe(url, height=560, scrolling=True)
                st.caption(f"If the frame stays blank, the camera site does not allow embedding: [open it directly]({url})")
            elif kind == "hls":
                render_hls_player(url)
            elif kind == "youtube":
                st.video(url)
            else:
                st.link_button("Open camera site ↗", url)
                st.caption("This camera can't be shown inside this page; it opens in a new tab.")
        else:
            st.info(
                f"No camera is set up for {sid} yet."
            )
# #                f"No camera is set up for {sid} yet. To add one, fill `camera_url` and "
#                 "`camera_kind` ('hls' for a live .m3u8 video stream, 'image' for a .jpg that refreshes, 'iframe' for a web page, "
#                 "'youtube', or 'link') for this row in the **asos_stations** table in Supabase."
                
        links = ["[FAA WeatherCams](https://weathercams.faa.gov/)"]
        if lat is not None and lon is not None:
            links.insert(0, f"[Webcams near {sid} (Windy)](https://www.windy.com/-Webcams/webcams?{lat:.3f},{lon:.3f},11)")
        st.caption("Find other cameras: " + " · ".join(links))

# Variables that get a chart: column -> list of (field, label, unit, color)
CHART_SPECS = {
    "Temp (°F)":        [("temp_f", "Temperature", "°F", "#e53935")],
    "Dew Pt (°F)":      [("dewp_f", "Dew Point", "°F", "#43a047")],
    "RH (%)":           [("rh", "Relative Humidity", "%", "#c0ca33")],
    "Wind (kt)":        [("wspd", "Wind", "kt", "#1e88e5"), ("wgst", "Gust", "kt", "#ab47bc")],
    "Gust (kt)":        [("wspd", "Wind", "kt", "#1e88e5"), ("wgst", "Gust", "kt", "#ab47bc")],
    "Wind Dir":         [("wdir_deg", "Wind Direction", "°", "#4fc3f7")],
    "Vis (mi)":         [("vis", "Visibility", "mi", "#26c6da")],
    "Ceiling (ft)":     [("ceiling", "Ceiling", "ft", "#ffa726")],
    "Press/3 Hr Δ (inHg)": [("altim", "Altimeter", "inHg", "#7e57c2")],
    "1h Pcp (in)":      [("precip", "Hourly Precip", "in", "#29b6f6")],
}
TEXT_COLUMNS = {"Weather": "wx_code", "Sky": "sky", "Cat": "cat", "Type": "type"}


def build_chart(hist, column):
    spec = CHART_SPECS[column]
    fig = go.Figure()
    for field, label, unit, color in spec:
        sub = hist[["time_ct", field]].dropna()
        if sub.empty:
            continue
        hover = "%{x|%-I:%M %p}<br>%{y:.2f} " + unit if unit == "inHg" else "%{x|%-I:%M %p}<br>%{y:.0f} " + unit
        if field == "precip":
            fig.add_bar(x=sub["time_ct"], y=sub[field], name=label, marker_color=color,
                        hovertemplate=hover.replace(":.0f", ":.2f") + "<extra></extra>")
        else:
            fig.add_scatter(
                x=sub["time_ct"], y=sub[field], name=label,
                mode="markers" if field == "wdir_deg" else "lines+markers",
                line=dict(color=color, width=3), marker=dict(size=6, color=color),
                hovertemplate=hover + "<extra>" + label + "</extra>",
            )
            last = sub.iloc[-1]
            val = f"{last[field]:.2f}" if unit == "inHg" else f"{last[field]:.0f}"
            fig.add_annotation(x=last["time_ct"], y=last[field], text=f"{val} {unit}",
                               showarrow=False, xshift=34, yshift=12,
                               font=dict(size=12, color=color))
    if not fig.data:
        return None
    title = spec[0][1] if len(spec) == 1 else "Wind and Gust"
    fig.update_layout(
        title=dict(text=title, x=0.5, xanchor="center", font=dict(size=14)),
        height=320, margin=dict(l=10, r=50, t=40, b=10),
        showlegend=len(fig.data) > 1, legend=dict(orientation="h", y=-0.2),
        xaxis=dict(tickformat="%-I:%M %p<br>%-m/%-d"),
    )
    if spec[0][0] == "wdir_deg":
        fig.update_yaxes(range=[0, 360], tickvals=[0, 90, 180, 270, 360],
                         ticktext=["N", "E", "S", "W", "N"])
    if spec[0][2] == "inHg":
        fig.update_yaxes(tickformat=".2f")
    if spec[0][0] in ("wspd", "precip", "vis", "ceiling", "rh"):
        fig.update_yaxes(rangemode="tozero")
    return fig


def render_history_panel(meta, column):
    sid = meta["station_id"]
    with st.container(border=True):
        top_l, top_r = st.columns([6, 1])
        top_l.subheader(f"{sid} — {column}")
        with top_r:
            close_button(f"hist_{sid}")

        hours = st.segmented_control(
            "Time window", options=[3, 6, 12, 24, 48], default=12,
            format_func=lambda h: f"{h} h", key=f"hrs_{sid}_{column}",
        ) or 12
        rows = load_history(sid, hours)
        if not rows:
            st.info(f"No observations stored for {sid} in the last {hours} hours.")
            return

        hist = pd.DataFrame([derive(r) for r in rows])
        hist["time_ct"] = hist["obs_time"].map(lambda t: t.astimezone(U.CENTRAL_TZ).replace(tzinfo=None))
        hist["Time (CT)"] = hist["obs_time"].map(U.fmt_ct)

        if column in CHART_SPECS:
            fields = [f for f, *_ in CHART_SPECS[column]]
            labels = {f: f"{lab} ({unit})" for f, lab, unit, _ in CHART_SPECS[column]}
            tbl = hist[["Time (CT)", "type"] + fields].rename(columns={**labels, "type": "Type"})
            fmt = {c: ("{:.2f}" if "inHg" in c or "(in)" in c else "{:,.0f}") for c in tbl.columns if c not in ("Time (CT)", "Type")}
            left, right = st.columns([1, 1.6], vertical_alignment="top")
            with left:
                st.dataframe(tbl.iloc[::-1].style.format(fmt, na_rep=""), hide_index=True,
                             height=320, width="stretch")
            with right:
                fig = build_chart(hist, column)
                if fig is None:
                    st.info("No values to plot in this window.")
                else:
                    st.plotly_chart(fig, width="stretch", key=f"chart_{sid}_{column}_{hours}")
            if column == "Ceiling (ft)":
                st.caption("Gaps in the ceiling line are times with no BKN/OVC/VV layer (no ceiling).")
            if column == "Press/3 Hr Δ (inHg)":
                st.caption("The 3 hr change is the altimeter change from the report closest to 3 hours earlier. "
                           "⇈/⇊ = change of 0.06 inHg or more within an hour (PRESRR/PRESFR criterion).")
        else:
            field = TEXT_COLUMNS.get(column)
            cols = ["Time (CT)", "type"] + ([field] if field else []) + (["wx"] if column == "Weather" else []) + ["raw"]
            tbl = hist[cols].rename(columns={"type": "Type", "wx_code": "Wx Code", "wx": "Weather",
                                              "sky": "Sky", "cat": "Cat", "raw": "METAR"})
            tbl = tbl.loc[:, ~tbl.columns.duplicated()]
            st.dataframe(tbl.iloc[::-1], hide_index=True, width="stretch", height=360)


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------

st.title("NWS Tulsa Airport Observations")
st.caption("ASOS/AWOS sites in the Tulsa County Warning Area — eastern Oklahoma and northwest Arkansas")

if "active" not in st.session_state:
    st.session_state.active = None   # {"station_id": ..., "column": ..., "region": ...}

try:
    stations = load_stations()
    latest = load_latest()
    last_run = load_last_run()
except Exception as e:  # noqa: BLE001
    st.error(f"Could not read from Supabase: {e}")
    st.stop()

if stations.empty:
    st.warning("No active stations in the asos_stations table. Run supabase/setup.sql first.")
    st.stop()

latest_by_id = {r["station_id"]: r for r in latest.to_dict("records")} if not latest.empty else {}
now_utc = datetime.now(timezone.utc)

# --- Status line ---------------------------------------------------------
newest = max((U.parse_ts(r["obs_time"]) for r in latest_by_id.values()), default=None)
info = []
if newest:
    info.append(f"**Newest observation:** {U.fmt_ct(newest)} CT ({U.age_minutes(newest)} min ago)")
if last_run:
    run_age = U.age_minutes(last_run["run_at"])
    info.append(f"**Collector last ran:** {run_age} min ago")
st.markdown(" · ".join(info) if info else "No observations collected yet.")
st.caption("Page refreshes every minute · collector runs every 5 minutes · "
           "click a station name for METAR/TAF, a value for its history, or Camera for the camera")
if last_run and not last_run.get("ok"):
    st.error(f"The last collector run failed: {last_run.get('message')}")
elif last_run and U.age_minutes(last_run["run_at"]) is not None and U.age_minutes(last_run["run_at"]) > 15:
    st.warning("The collector has not run in over 15 minutes. Check the pg_cron job in Supabase.")

# --- Build rows ------------------------------------------------------------
records, not_reporting = [], []
for meta in stations.to_dict("records"):
    rec = latest_by_id.get(meta["station_id"])
    age = U.age_minutes(rec["obs_time"]) if rec else None
    if rec is None or age is None or age > NOT_REPORTING_HOURS * 60:
        not_reporting.append((meta, rec))
        continue
    d = derive(rec)
    records.append({"meta": meta, "rec": rec, "d": d, "row": table_row(meta, d)})

# --- Summary cards ---------------------------------------------------------
if records:
    def _pick(key, fn):
        vals = [(r["d"][key], r) for r in records if r["d"][key] is not None]
        return fn(vals, key=lambda x: x[0]) if vals else (None, None)

    cig, cig_r = _pick("ceiling", min)
    gust, gust_r = _pick("wgst", max)
    n_ifr = sum(1 for r in records if r["d"]["cat"] in ("IFR", "LIFR"))
    n_wx = sum(1 for r in records if r["d"]["wx"])
    c1, c2, c3, c4 = st.columns(4)
    def _at(r):
        return f" — {r['meta']['station_id']}" if r else ""

    c1.metric("Lowest Ceiling",
              f"{cig_r['meta']['station_id']} - {cig:,.0f} ft" if cig is not None else "No ceilings")
    c2.metric("Peak gust" + _at(gust_r), f"{gust:.0f} kt" if gust is not None else "None")
    c3.metric("Sites IFR/LIFR", f"{n_ifr} of {len(records)}")
    c4.metric("Sites reporting weather", f"{n_wx}")
else:
    st.warning("No recent observations yet. If you just ran setup.sql, give the collector a few minutes.")

# --- Region tables -----------------------------------------------------------
def section_of(station_id):
    return "TAF Airports" if station_id in TAF_AIRPORTS else "Other Airports"


def section_sort_key(r):
    sid = r["meta"]["station_id"]
    if sid in TAF_AIRPORTS:
        return (TAF_AIRPORTS.index(sid), 0)
    return (len(TAF_AIRPORTS), r["meta"].get("sort_order") or 999)


for region in SECTIONS:
    reg = sorted((r for r in records if section_of(r["meta"]["station_id"]) == region),
                 key=section_sort_key)
    if not reg:
        continue
    st.subheader(region)
    table_df = pd.DataFrame([r["row"] for r in reg], columns=COLUMNS)
    wx_width, row_height = weather_layout(table_df["Weather"].tolist())
    event = st.dataframe(
        style_table(table_df), hide_index=True, width="stretch",
        key=f"tbl_{region}", on_select="rerun", selection_mode="single-cell",
        row_height=row_height,
        column_config={"Weather": st.column_config.TextColumn("Weather", width=wx_width)},
    )

    # Which cell is selected in this table right now?
    cells = []
    try:
        cells = event["selection"]["cells"] if event else []
    except (KeyError, TypeError):
        cells = getattr(getattr(event, "selection", None), "cells", []) or []
    cur = None
    if cells:
        c = cells[0]
        row_idx, col = (c["row"], c["column"]) if isinstance(c, dict) else (c[0], c[1])
        if 0 <= row_idx < len(reg):
            cur = (reg[row_idx]["meta"]["station_id"], col)

    # A new click in this table becomes the one open panel on the page.
    prev_key = f"prev_sel_{region}"
    if cur is not None and cur != st.session_state.get(prev_key):
        st.session_state.active = {"region": region, "station_id": cur[0], "column": cur[1]}
    st.session_state[prev_key] = cur

    act = st.session_state.active
    if act and act["region"] == region:
        match = next((r for r in reg if r["meta"]["station_id"] == act["station_id"]), None)
        if match:
            col = act["column"]
            if col == "Site":
                render_site_panel(match["meta"], match["rec"])
            elif col == "Camera":
                render_camera_panel(match["meta"], match["rec"])
            elif col in ("Obs Time (CT)", "Age (min)"):
                render_site_panel(match["meta"], match["rec"])
            else:
                render_history_panel(match["meta"], col)

# --- Not reporting --------------------------------------------------------------
if not_reporting:
    with st.expander(f"Not reporting in the last {NOT_REPORTING_HOURS} hours ({len(not_reporting)})"):
        st.dataframe(pd.DataFrame([{
            "Station": m["station_id"], "Name": m["name"], "Section": section_of(m["station_id"]),
            "Last ob (CT)": U.fmt_ct(r["obs_time"]) if r else "none in 24 h",
        } for m, r in not_reporting]), hide_index=True)
        st.caption("A site that never shows up may have a different identifier. In the Supabase SQL "
                   "editor, `select * from discover_asos();` lists reporting sites in the area that are "
                   "not in the station table yet.")

# --- Notes ------------------------------------------------------------------------
with st.expander("About these numbers"):
    st.markdown(
        """
- **Source:** METAR/SPECI reports from the AWC API, stored in Supabase every 5 minutes. Most ASOS reports are hourly; AWOS sites are 20 minute reports; SPECIs appear within 5 minutes of being sent. 
- **Temperature/dew point** use the precise T-group from remarks when the station sends it. 
- **Press/3 Hr Δ** shows the altimeter from the METAR A-group, then the change from the report closest to 3 hours earlier: ↑ rising, ↓ falling, → steady (±0.01 inHg or less), ⇈/⇊ rising/falling rapidly (≥ 0.06 inHg in an hour, or PRESRR/PRESFR in remarks).
Until 3 hours of history exist, the METAR 5appp group is used when present. 
- **Cat** is the flight category from ceiling and visibility: VFR, MVFR (≤3000 ft or ≤5 mi), IFR (<1000 ft or <3 mi), LIFR (<500 ft or <1 mi). 
- **Age** turns red after 75 minutes. 
""" )
