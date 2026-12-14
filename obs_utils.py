"""Pure helper functions for the ASOS observation monitor.

Nothing in here imports Streamlit or Supabase, so it can be unit-tested
on its own.
"""
import math
import re
from datetime import datetime, timezone
from fractions import Fraction
from zoneinfo import ZoneInfo

CENTRAL_TZ = ZoneInfo("America/Chicago")


# ---------------------------------------------------------------------------
# Basic conversions
# ---------------------------------------------------------------------------

def _num(v):
    """float(v) or None for None/NaN/garbage."""
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def c_to_f(c):
    c = _num(c)
    return None if c is None else c * 9.0 / 5.0 + 32.0


def relative_humidity(temp_c, dewp_c):
    """RH (%) from temperature and dew point in deg C (Magnus, Alduchov & Eskridge 1996)."""
    t, td = _num(temp_c), _num(dewp_c)
    if t is None or td is None:
        return None
    a, b = 17.625, 243.04
    rh = 100.0 * math.exp(a * td / (b + td)) / math.exp(a * t / (b + t))
    return max(0.0, min(100.0, rh))


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------

def parse_ts(value):
    """ISO string / datetime -> aware UTC datetime (or None)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def fmt_ct(value, with_date=True):
    dt = parse_ts(value)
    if dt is None:
        return ""
    ct = dt.astimezone(CENTRAL_TZ)
    hm = ct.strftime("%I:%M").lstrip("0") + ct.strftime("%p").lower()
    return f"{ct.month}/{ct.day} {hm}" if with_date else hm


def age_minutes(value, now=None):
    dt = parse_ts(value)
    if dt is None:
        return None
    now = now or datetime.now(timezone.utc)
    return int((now - dt).total_seconds() // 60)


# ---------------------------------------------------------------------------
# Present weather decoding
# ---------------------------------------------------------------------------

_DESCRIPTORS = {
    "MI": "Shallow", "PR": "Partial", "BC": "Patches of", "DR": "Low Drifting",
    "BL": "Blowing", "SH": "Showers", "TS": "Thunderstorm", "FZ": "Freezing",
}
_PHENOMENA = {
    "DZ": "Drizzle", "RA": "Rain", "SN": "Snow", "SG": "Snow Grains",
    "IC": "Ice Crystals", "PL": "Ice Pellets", "GR": "Hail", "GS": "Small Hail",
    "UP": "Unknown Precip", "BR": "Mist", "FG": "Fog", "FU": "Smoke",
    "VA": "Volcanic Ash", "DU": "Dust", "SA": "Sand", "HZ": "Haze",
    "PY": "Spray", "PO": "Dust Whirls", "SQ": "Squalls", "FC": "Funnel Cloud",
    "SS": "Sandstorm", "DS": "Duststorm",
}


def _decode_wx_token(tok):
    tok = tok.strip()
    if not tok:
        return ""
    if tok == "+FC":
        return "Tornado/Waterspout"
    intensity = ""
    vicinity = False
    if tok.startswith("-"):
        intensity, tok = "Light", tok[1:]
    elif tok.startswith("+"):
        intensity, tok = "Heavy", tok[1:]
    if tok.startswith("VC"):
        vicinity, tok = True, tok[2:]

    descs = []
    while len(tok) >= 2 and tok[:2] in _DESCRIPTORS:
        descs.append(tok[:2])
        tok = tok[2:]
    phen = [_PHENOMENA.get(tok[i:i + 2], tok[i:i + 2]) for i in range(0, len(tok), 2)]
    phen_txt = " and ".join(phen)

    if "TS" in descs:
        base = "Thunderstorm"
        if phen_txt:
            lead = f"{intensity} " if intensity else ""
            base += f" with {lead}{phen_txt}"
        text = base
    else:
        words = []
        if intensity:
            words.append(intensity)
        for d in descs:
            if d != "SH":
                words.append(_DESCRIPTORS[d])
        words.append(phen_txt or "")
        if "SH" in descs:
            words.append("Showers")
        text = " ".join(w for w in words if w)
    if vicinity:
        text += " in Vicinity"
    return text.strip()


def decode_wx(wx_string):
    """'-TSRA BR' -> 'Thunderstorm with Light Rain, Mist'."""
    if not wx_string or not isinstance(wx_string, str):
        return ""
    return ", ".join(t for t in (_decode_wx_token(x) for x in wx_string.split()) if t)


# ---------------------------------------------------------------------------
# Sky / ceiling / flight category (parsed from the raw METAR)
# ---------------------------------------------------------------------------

_SKY_RE = re.compile(r"\b(FEW|SCT|BKN|OVC|VV)(\d{3}|///)(CB|TCU)?\b")
_CLR_RE = re.compile(r"\b(CLR|SKC|NCD|NSC)\b")


def _metar_body(raw):
    """Part of the METAR before RMK (remarks can contain look-alike groups)."""
    if not raw:
        return ""
    return raw.split(" RMK")[0]


def sky_layers(raw):
    """List of (cover, base_ft or None, suffix)."""
    out = []
    for cover, base, suffix in _SKY_RE.findall(_metar_body(raw)):
        out.append((cover, None if base == "///" else int(base) * 100, suffix or ""))
    return out


def sky_text(raw):
    layers = sky_layers(raw)
    if layers:
        return " ".join(
            f"{c}{'///' if b is None else f'{b // 100:03d}'}{s}" for c, b, s in layers
        )
    m = _CLR_RE.search(_metar_body(raw))
    return m.group(1) if m else ""


def ceiling_ft(raw):
    """Lowest BKN/OVC/VV base in feet, or None if no ceiling."""
    bases = [b for c, b, _ in sky_layers(raw) if c in ("BKN", "OVC", "VV") and b is not None]
    return min(bases) if bases else None


def flight_category(ceiling, vis_mi):
    """VFR / MVFR / IFR / LIFR from ceiling (ft) and visibility (SM)."""
    ceiling, vis = _num(ceiling), _num(vis_mi)
    if ceiling is None and vis is None:
        return ""
    cig = ceiling if ceiling is not None else 1e9
    v = vis if vis is not None else 1e9
    if cig < 500 or v < 1:
        return "LIFR"
    if cig < 1000 or v < 3:
        return "IFR"
    if cig <= 3000 or v <= 5:
        return "MVFR"
    return "VFR"


FLIGHT_CAT_COLORS = {
    "VFR": "#2e7d32",
    "MVFR": "#1565c0",
    "IFR": "#c62828",
    "LIFR": "#8e24aa",
}


# ---------------------------------------------------------------------------
# Visibility / wind formatting
# ---------------------------------------------------------------------------

def fmt_vis(vis_mi):
    v = _num(vis_mi)
    if v is None:
        return ""
    if v >= 10:
        return "10"
    whole = int(v)
    frac = Fraction(v - whole).limit_denominator(16)
    if frac == 0:
        return str(whole)
    if whole == 0:
        return f"{frac.numerator}/{frac.denominator}"
    return f"{whole} {frac.numerator}/{frac.denominator}"


def fmt_wind_dir(wdir):
    if wdir is None:
        return ""
    s = str(wdir).strip().upper()
    if s in ("", "NONE", "NAN"):
        return ""
    if s == "VRB":
        return "VRB"
    n = _num(s)
    return "" if n is None else f"{int(round(n)):03d}"


def fmt_wind_speed(kt):
    v = _num(kt)
    if v is None:
        return ""
    return "Calm" if v == 0 else str(int(round(v)))


def fmt_gust(kt):
    v = _num(kt)
    return "" if v is None or v == 0 else str(int(round(v)))


# ---------------------------------------------------------------------------
# Pressure tendency
# ---------------------------------------------------------------------------

STEADY_INHG = 0.01      # |change| <= this is "steady"
RAPID_1H_INHG = 0.06    # PRESRR / PRESFR criterion: >= 0.06 inHg per hour


def pressure_tendency(altim_now, altim_3h=None, altim_1h=None, pres_tend_mb=None, raw=None):
    """Return (label, change_3h_inhg, direction).

    direction is one of 'rising', 'falling', 'steady', 'rising rapidly',
    'falling rapidly' or '' when unknown. The 3-h change comes from the
    stored history; if that is not available yet, the METAR 5appp group
    (pres_tend_mb) is used.
    """
    now = _num(altim_now)
    a3, a1 = _num(altim_3h), _num(altim_1h)
    change = None
    if now is not None and a3 is not None:
        change = round(now - a3, 2)
    elif _num(pres_tend_mb) is not None:
        change = round(_num(pres_tend_mb) * 0.0295300, 2)

    rapid_up = rapid_down = False
    if raw:
        rapid_up = "PRESRR" in raw
        rapid_down = "PRESFR" in raw
    if now is not None and a1 is not None:
        d1 = now - a1
        rapid_up = rapid_up or d1 >= RAPID_1H_INHG - 1e-9
        rapid_down = rapid_down or d1 <= -RAPID_1H_INHG + 1e-9

    if rapid_up:
        arrow, direction = "⇈", "rising rapidly"
    elif rapid_down:
        arrow, direction = "⇊", "falling rapidly"
    elif change is None:
        return "", None, ""
    elif change > STEADY_INHG:
        arrow, direction = "↑", "rising"
    elif change < -STEADY_INHG:
        arrow, direction = "↓", "falling"
    else:
        arrow, direction = "→", "steady"

    if change is None:
        label = arrow
    elif change == 0:
        label = f"{arrow} 0.00"
    else:
        label = f"{arrow} {change:+.2f}"
    return label, change, direction


def altimeter_with_change(altim, tend_label):
    """'30.01 / ↓ -0.05' for the combined Altimeter/3 Hr Change column."""
    a = _num(altim)
    if a is None:
        return ""
    return f"{a:.2f} / {tend_label}" if tend_label else f"{a:.2f}"


TENDENCY_COLORS = {
    "rising": "#43a047",
    "rising rapidly": "#00e676",
    "falling": "#ef6c00",
    "falling rapidly": "#ff1744",
    "steady": "",
}


# ---------------------------------------------------------------------------
# TAF formatting
# ---------------------------------------------------------------------------

def format_taf(raw_taf):
    """Put each FM/TEMPO/BECMG/PROB group on its own indented line."""
    if not raw_taf:
        return ""
    txt = " ".join(raw_taf.split())
    txt = re.sub(r"\s+(?=FM\d{6}|BECMG|PROB\d{2})", "\n     ", txt)
    txt = re.sub(r"(?<!PROB\d{2})\s+(?=TEMPO)", "\n     ", txt)  # keep 'PROB30 TEMPO' together
    return txt
