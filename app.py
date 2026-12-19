import io
import re
from datetime import date, timedelta

import altair as alt
import pandas as pd
import streamlit as st

st.set_page_config(page_title="Study Dashboard", page_icon="📚", layout="wide")

SCOPES = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


# ---------- sidebar settings ----------
with st.sidebar:
    st.header("Settings")
    dur_unit = st.radio("Numeric `duration` is in", ["minutes", "hours"], horizontal=True)
    tgt_unit = st.radio("Numeric targets are in", ["hours", "minutes"], horizontal=True)
    dayfirst = st.checkbox("Dates are DD/MM/YYYY", value=True)
    if st.button("🔄 Refresh data now"):
        st.cache_data.clear()


# ---------- data loading ----------
def norm(col: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", col.strip().lower()).strip("_")


def to_hours(value, numeric_unit: str):
    """Accepts '1:30', '1:30:00', '1,5', 90 ... and returns hours as float."""
    s = str(value).strip().replace(",", ".")
    if not s:
        return None
    try:
        if ":" in s:
            p = [float(x) for x in s.split(":")] + [0, 0]
            return p[0] + p[1] / 60 + p[2] / 3600
        v = float(s)
    except ValueError:
        return None
    return v / 60 if numeric_unit == "minutes" else v


def get_cfg() -> dict:
    """Reads [sheet] from secrets (or a bare csv_url). Returns {} if nothing is found."""
    try:
        if "sheet" in st.secrets:
            return dict(st.secrets["sheet"])
        if "csv_url" in st.secrets:
            return {"csv_url": st.secrets["csv_url"]}
    except Exception:
        pass
    return {}


def to_frame(values: list) -> pd.DataFrame:
    """Finds the header row (the one containing 'date' and 'duration') in the first 15 rows."""
    width = max((len(r) for r in values), default=0)
    values = [list(r) + [""] * (width - len(r)) for r in values]
    for i, row in enumerate(values[:15]):
        cols = [norm(c) for c in row]
        if "date" in cols and "duration" in cols:
            df = pd.DataFrame(values[i + 1 :], columns=cols)
            return df.loc[:, [c for c in df.columns if c]]  # drop unnamed columns (e.g. "No.")
    seen = [[norm(c) for c in r if str(c).strip()] for r in values[:3]]
    raise RuntimeError(
        "Could not find a header row containing both 'date' and 'duration'. "
        f"First rows the app received (cleaned names): {seen}. "
        "If this is not your log, the link points to a different tab: re-publish the log tab as CSV."
    )


@st.cache_data(ttl=300, show_spinner="Loading data from Google Sheets...")
def load_raw(cfg: dict) -> pd.DataFrame:
    if "csv_url" in cfg:
        # Mode A: sheet published to the web as CSV (no Google Cloud needed)
        import csv

        import requests

        url = str(cfg["csv_url"]).strip()
        headers = {"User-Agent": "Mozilla/5.0"}
        r = requests.get(url, timeout=30, headers=headers)
        if r.status_code != 200 and "/pub" in url and "gid=" not in url:
            sep = "&" if "?" in url else "?"
            r = requests.get(f"{url}{sep}gid=0&single=true", timeout=30, headers=headers)
        if r.status_code != 200:
            raise RuntimeError(
                f"Google returned HTTP {r.status_code} for the CSV link. Open the link in your "
                "browser: it should download a .csv file. If it does not, re-publish the tab as "
                "CSV (File -> Share -> Publish to web) and use the new link."
            )
        if r.text.lstrip().lower().startswith("<"):
            raise RuntimeError(
                "The link returned a web page, not CSV. Publish a single tab (not 'Entire "
                "document') with format 'Comma-separated values (.csv)'."
            )
        r.encoding = "utf-8"
        return to_frame(list(csv.reader(io.StringIO(r.text))))

    # Mode B: private sheet read through a free service account
    import gspread
    from google.oauth2.service_account import Credentials

    creds = Credentials.from_service_account_info(
        dict(st.secrets["gcp_service_account"]), scopes=SCOPES
    )
    ws = gspread.authorize(creds).open_by_key(cfg["id"]).worksheet(cfg.get("worksheet", "Sheet1"))
    return to_frame(ws.get_all_values())


def prepare(raw: pd.DataFrame) -> pd.DataFrame:
    df = raw.copy()
    df["date"] = pd.to_datetime(df["date"], dayfirst=dayfirst, errors="coerce")
    df = df.dropna(subset=["date"])
    df["date"] = df["date"].dt.normalize()
    df["hours"] = df["duration"].apply(lambda v: to_hours(v, dur_unit))
    df = df.dropna(subset=["hours"])
    df["effort"] = pd.to_numeric(df.get("effort"), errors="coerce")
    df["daily_target_h"] = df["daily_target"].apply(lambda v: to_hours(v, tgt_unit))
    df["weekly_target_h"] = df["weekly_target"].apply(lambda v: to_hours(v, tgt_unit))
    df["week_start"] = df["date"] - pd.to_timedelta(df["date"].dt.weekday, unit="D")
    df["weekday"] = pd.Categorical(
        df["date"].dt.weekday.map(lambda i: WEEKDAYS[i]), categories=WEEKDAYS, ordered=True
    )
    for c in ["sprint", "topic", "activity", "part_of_day"]:
        df[c] = df[c].replace("", "—") if c in df else "—"
    return df


def streak(active_days: set, today: date) -> int:
    d = today if today in active_days else today - timedelta(days=1)
    n = 0
    while d in active_days:
        n += 1
        d -= timedelta(days=1)
    return n


# ---------- load ----------
cfg = get_cfg()
if not cfg:
    try:
        seen = list(st.secrets.keys())
    except Exception:
        seen = []
    st.warning(
        "No `[sheet]` secret found. In Streamlit Cloud open this app's Settings -> Secrets, "
        "paste the `[sheet]` block, click Save, then Reboot app."
    )
    st.caption(f"Secret names this app can see: {seen if seen else 'none'}")
    url = st.text_input("Temporary workaround: paste your published CSV link here (not saved)")
    if not url:
        st.stop()
    cfg = {"csv_url": url.strip()}

try:
    data = prepare(load_raw(cfg))
except Exception as e:
    st.error(f"Could not load data: {e}")
    st.stop()

if data.empty:
    st.warning("No valid rows found. Check the date and duration columns.")
    st.stop()

today = pd.Timestamp.today().normalize()
week_start = today - pd.Timedelta(days=today.weekday())

# ---------- helpers ----------
def fmt(h):
    hh, mm = divmod(int(round(h * 60)), 60)
    return f"{hh}h {mm}m" if hh and mm else (f"{hh}h" if hh else f"{mm}m")


try:
    dark = st.context.theme.type != "light"
except Exception:
    dark = st.get_option("theme.base") != "light"
FG = "#e8e8e8" if dark else "#222222"
TOPIC_COLORS = {"Education Theory": "#4a8a7d", "Education Project": "#41a592",
                "Management": "#c76d8a", "Market Research": "#e09f4c"}
EXTRA = ["#7a8fc7", "#b08ad6", "#8c8c8c", "#d6c14a"]
topics_all = sorted(data["topic"].unique(), key=lambda t: (t not in TOPIC_COLORS, t))
topic_scale = alt.Scale(domain=topics_all,
                        range=[TOPIC_COLORS.get(t, EXTRA[i % len(EXTRA)]) for i, t in enumerate(topics_all)])

multi_year = data["date"].dt.isocalendar()["year"].nunique() > 1


def wlabel(ws):
    ic = pd.Timestamp(ws).isocalendar()
    return f"W{ic[1]:02d}" + (f" '{str(ic[0])[2:]}" if multi_year else "")


data["week_label"] = data["week_start"].map(wlabel)
week_order = [wlabel(w) for w in sorted(data["week_start"].unique())]
sprint_order = list(data.groupby("sprint")["date"].min().sort_values().index)

today = pd.Timestamp.today().normalize()
this_week = today - pd.Timedelta(days=today.weekday())
daily_all = data.groupby("date").agg(hours=("hours", "sum"), target=("daily_target_h", "max"))
weekly_all = data.groupby("week_start").agg(hours=("hours", "sum"), target=("weekly_target_h", "max"))
last = lambda x: x.dropna().iloc[-1] if x.notna().any() else None
t_day, t_week = last(daily_all["target"]), last(weekly_all["target"])
h_today, h_week = daily_all["hours"].get(today, 0.0), weekly_all["hours"].get(this_week, 0.0)
h_month = data.loc[(data["date"].dt.year == today.year) & (data["date"].dt.month == today.month), "hours"].sum()

if "reset" not in st.session_state:
    st.session_state["reset"] = 0
rk = st.session_state["reset"]

st.title("📚 Education Overview")
tab_o, tab_l, tab_g = st.tabs(["📊 Overview", "📝 Study Log", "🗓️ Weekly Grid"])

# =============== OVERVIEW ===============
with tab_o:
    k = st.columns(5)
    k[0].metric("Today", fmt(h_today), f"{h_today / t_day * 100:.0f}% of target" if t_day else None)
    k[1].metric("This week", fmt(h_week), f"{h_week / t_week * 100:.0f}% of target" if t_week else None)
    k[2].metric("This month", fmt(h_month))
    k[3].metric("Streak", f"{streak({d.date() for d in daily_all.index}, today.date())} days")
    k[4].metric("Avg effort", f"{data['effort'].mean():.1f}")
    if t_week:
        el, left = today.weekday() + 1, 7 - today.weekday()
        proj = h_week / el * 7
        st.caption(f"Week forecast: **{fmt(proj)}** at the current pace ({proj - t_week:+.1f} h vs target) · "
                   f"need **{fmt(max(t_week - h_week, 0) / left)}** per remaining day")

    # ---- weekly stacked bars ----
    st.subheader(f"Weekly Study Hours vs. {fmt(t_week)} Target" if t_week else "Weekly Study Hours")
    st.caption("Click any bar to filter topics, rhythm and sessions below")
    wk = data.groupby(["week_label", "topic"], as_index=False)["hours"].sum()
    wk_tot = wk.groupby("week_label", as_index=False)["hours"].sum()
    wk_tot["label"] = wk_tot["hours"].map(fmt)
    wsel = alt.selection_point(name="wsel", fields=["week_label"])
    x = alt.X("week_label:N", sort=week_order, title=None, axis=alt.Axis(labelAngle=0))
    ya = alt.Axis(labelExpr="datum.value + 'h'", title=None)
    bars = alt.Chart(wk).mark_bar(cornerRadiusTopLeft=3, cornerRadiusTopRight=3).encode(
        x=x, y=alt.Y("hours:Q", axis=ya),
        color=alt.Color("topic:N", scale=topic_scale, legend=alt.Legend(orient="top", title=None)),
        opacity=alt.condition(wsel, alt.value(1), alt.value(0.35)),
        tooltip=["week_label", "topic", alt.Tooltip("hours:Q", format=".2f")])
    lbl = alt.Chart(wk_tot).mark_text(dy=-8, fontWeight="bold", color=FG).encode(x=x, y="hours:Q", text="label:N")
    layers = bars + lbl
    if t_week:
        layers += alt.Chart(pd.DataFrame({"y": [t_week]})).mark_rule(color="#c76d8a", strokeDash=[6, 4]).encode(y="y:Q")
    ev1 = st.altair_chart(layers.add_params(wsel).properties(height=300), use_container_width=True,
                          on_select="rerun", selection_mode="wsel", key=f"wk{rk}")

    # ---- sprint + effort ----
    c1, c2 = st.columns([2, 3])
    with c1:
        st.subheader("Study Hours by Sprint")
        sp = data.groupby(["sprint", "topic"], as_index=False)["hours"].sum()
        sp_tot = sp.groupby("sprint", as_index=False)["hours"].sum()
        sp_tot["label"] = sp_tot["hours"].map(fmt)
        ssel = alt.selection_point(name="ssel", fields=["sprint"])
        xs = alt.X("sprint:N", sort=sprint_order, title=None, axis=alt.Axis(labelAngle=0))
        b2 = alt.Chart(sp).mark_bar(cornerRadiusTopLeft=3, cornerRadiusTopRight=3).encode(
            x=xs, y=alt.Y("hours:Q", axis=ya),
            color=alt.Color("topic:N", scale=topic_scale, legend=None),
            opacity=alt.condition(ssel, alt.value(1), alt.value(0.35)),
            tooltip=["sprint", "topic", alt.Tooltip("hours:Q", format=".2f")])
        l2 = alt.Chart(sp_tot).mark_text(dy=-8, fontWeight="bold", color=FG).encode(x=xs, y="hours:Q", text="label:N")
        ev2 = st.altair_chart((b2 + l2).add_params(ssel).properties(height=260), use_container_width=True,
                              on_select="rerun", selection_mode="ssel", key=f"sp{rk}")
    with c2:
        st.subheader("Average Effort by Week")
        ef = data.groupby("week_label", as_index=False)["effort"].mean()
        esel = alt.selection_point(name="esel", fields=["week_label"])
        xe = alt.X("week_label:N", sort=week_order, title=None, axis=alt.Axis(labelAngle=0))
        b3 = alt.Chart(ef).mark_bar(cornerRadiusTopLeft=3, cornerRadiusTopRight=3, color="#c76d8a").encode(
            x=xe, y=alt.Y("effort:Q", title=None), opacity=alt.condition(esel, alt.value(1), alt.value(0.35)),
            tooltip=["week_label", alt.Tooltip("effort:Q", format=".1f")])
        l3 = alt.Chart(ef).mark_text(dy=-8, fontWeight="bold", color=FG).encode(
            x=xe, y="effort:Q", text=alt.Text("effort:Q", format=".1f"))
        ev3 = st.altair_chart((b3 + l3).add_params(esel).properties(height=260), use_container_width=True,
                              on_select="rerun", selection_mode="esel", key=f"ef{rk}")

    # ---- apply click filters ----
    sel_w = {d["week_label"] for d in ev1.selection.get("wsel", [])} | {d["week_label"] for d in ev3.selection.get("esel", [])}
    sel_s = {d["sprint"] for d in ev2.selection.get("ssel", [])}
    f = data
    if sel_w:
        f = f[f["week_label"].isin(sel_w)]
    if sel_s:
        f = f[f["sprint"].isin(sel_s)]
    if sel_w or sel_s:
        a, b = st.columns([5, 1])
        a.info("Filtered by: " + ", ".join(sorted(sel_w, key=week_order.index) + sorted(sel_s)))
        if b.button("Clear selection"):
            st.session_state["reset"] += 1
            st.rerun()

    # ---- rhythm + topics ----
    r1, r2 = st.columns(2)
    with r1:
        st.subheader("Time of Day Rhythm")
        pod = f.assign(p=f["part_of_day"].str.strip().str.title()).groupby("p")["hours"].sum()
        tot = max(f["hours"].sum(), 1e-9)
        cards = "".join(
            f'<div style="background:rgba(74,138,125,.18);border-radius:12px;padding:14px 16px">'
            f'<div style="opacity:.7">{p}</div><div style="font:600 1.5rem monospace">{fmt(pod.get(p, 0))}</div>'
            f'<div style="color:#4a8a7d;font-weight:600">{pod.get(p, 0) / tot * 100:.0f}% of time</div></div>'
            for p in ["Morning", "Afternoon", "Evening", "Night"])
        st.markdown(f'<div style="display:grid;grid-template-columns:1fr 1fr;gap:12px">{cards}</div>',
                    unsafe_allow_html=True)
    with r2:
        st.subheader("Hours by Topic")
        tp = f.groupby("topic", as_index=False)["hours"].sum()
        tp["label"] = tp["hours"].map(fmt)
        tb = alt.Chart(tp).mark_bar().encode(
            y=alt.Y("topic:N", sort="-x", title=None), x=alt.X("hours:Q", title=None, axis=alt.Axis(labelExpr="datum.value + 'h'")),
            color=alt.Color("topic:N", scale=topic_scale, legend=None), tooltip=["topic", "label"])
        tt = alt.Chart(tp).mark_text(align="left", dx=4, color=FG).encode(y=alt.Y("topic:N", sort="-x"), x="hours:Q", text="label:N")
        st.altair_chart((tb + tt).properties(height=max(150, 40 * len(tp))), use_container_width=True)

    # ---- daily trend ----
    st.subheader("Daily hours vs target")
    days = pd.date_range(f["date"].min(), f["date"].max())
    dd = f.groupby("date").agg(hours=("hours", "sum"), target=("daily_target_h", "max")).reindex(days).rename_axis("date").reset_index()
    dd["hours"], dd["target"] = dd["hours"].fillna(0), dd["target"].ffill()
    dd["avg7"] = dd["hours"].rolling(7, min_periods=1).mean()
    bd = alt.Chart(dd).encode(x=alt.X("date:T", title=None))
    st.altair_chart((bd.mark_bar(opacity=0.7, color="#4a8a7d").encode(y=alt.Y("hours:Q", title="Hours"), tooltip=["date:T", alt.Tooltip("hours:Q", format=".2f")])
                     + bd.mark_line(color="#c76d8a", strokeDash=[5, 3]).encode(y="target:Q")
                     + bd.mark_line(color="#e09f4c").encode(y="avg7:Q")).properties(height=240), use_container_width=True)
    st.caption("Bars: hours per day · pink dashed: daily target · orange: 7-day average")

# =============== STUDY LOG ===============
with tab_l:
    cols = ["date", "time_start", "time_end", "activity", "topic", "sprint", "effort", "part_of_day"]
    log = data.sort_values("date", ascending=False)
    view = log[[c for c in cols if c in log]].copy()
    view["date"] = view["date"].dt.date
    view.insert(min(3, len(view.columns)), "duration", log["hours"].map(fmt))
    st.dataframe(view, hide_index=True, use_container_width=True)

# =============== WEEKLY GRID ===============
with tab_g:
    tgt = f" (Target: {fmt(t_day)} / day · {fmt(t_week)} / week)" if t_day and t_week else ""
    st.subheader(f"Weekly Study Heatmap{tgt}")
    cell = data.groupby(["week_start", data["date"].dt.weekday])["hours"].sum().to_dict()
    cap = max(cell.values())
    rows = ""
    for w in pd.date_range(data["week_start"].min(), data["week_start"].max(), freq="7D"):
        tds, total = "", 0.0
        for i in range(7):
            h = cell.get((w, i), 0.0)
            total += h
            if h > 0:
                tds += (f'<td style="background:rgba(74,138,125,{0.15 + 0.65 * h / cap:.2f});border-radius:8px;'
                        f'padding:10px 4px;font-weight:600">{fmt(h)}</td>')
            else:
                tds += '<td style="background:rgba(128,128,128,.12);border-radius:8px;padding:10px 4px;opacity:.6">–</td>'
        ok = t_week and total >= t_week
        pill = "background:rgba(46,160,67,.28)" if ok else "background:rgba(128,128,128,.15)"
        rows += (f'<tr><td style="text-align:left;font-weight:700">{wlabel(w)}</td>{tds}'
                 f'<td><span style="{pill};border-radius:8px;padding:5px 10px;font-weight:600">{fmt(total)}</span></td></tr>')
    head_cells = "".join(f'<th style="opacity:.6;font-weight:600">{d}</th>' for d in ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"])
    st.markdown(
        f'<table style="width:100%;border-collapse:separate;border-spacing:6px 8px;text-align:center;font-family:monospace">'
        f'<tr><th style="text-align:left;opacity:.6">WEEK</th>{head_cells}<th style="opacity:.6">TOTAL</th></tr>{rows}</table>',
        unsafe_allow_html=True)