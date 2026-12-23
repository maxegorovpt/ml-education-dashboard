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
    dur_unit = tgt_unit = "hours"  # all numeric values in the sheet are hours
    dayfirst = True  # dates are DD/MM/YYYY
    if st.button("🔄 Refresh data now", type="primary", use_container_width=True):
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
st.markdown("""
<style>
[data-testid='stSidebar'] .stButton button {height:3.6rem; border-radius:12px}
[data-testid='stSidebar'] .stButton button p {font-size:1.2rem; font-weight:700}

/* все метрики одной высоты */
[data-testid='stMetric'] {
    background:#FFFFFF; border:1px solid #ECECEC; border-radius:12px;
    padding:12px 16px; box-shadow:0 2px 8px rgba(0,0,0,.06);
    min-height:8.5rem; box-sizing:border-box;
}
/* плашка с процентом в новой палитре */
[data-testid='stMetricDelta'] {background:#FDE6D5 !important; color:#474747 !important}
[data-testid='stMetricDelta'] svg {fill:#474747 !important; color:#474747 !important}
[class*='st-key-podbtn'] button {
    min-height:8rem; justify-content:flex-start; text-align:left; padding:14px 16px;
    background:#FFFFFF; color:#333333; border:1px solid #ECECEC; border-radius:12px;
}
[class*='st-key-podbtn'] button p:nth-of-type(2) {font-size:1.5rem; font-family:monospace}
[class*='st-key-podbtn'] button[kind='primary'] {background:rgba(249,181,131,.45); border-color:#E8833A}
</style>
""", unsafe_allow_html=True)


def fmt(h):
    hh, mm = divmod(int(round(h * 60)), 60)
    return f"{hh}h {mm}m" if hh and mm else (f"{hh}h" if hh else f"{mm}m")


FG = "#333333"
PRIMARY = "#474747"   # тёмно-серый
SECOND = "#F9B583"    # оранжевый
ACCENT = "#E8833A"    # насыщенный оранжевый для линий цели
NEUTRAL = "#D4D4D4"
PRGB = "249,181,131"  # оранжевый для заливок
PALETTE = ["#474747", "#F9B583", "#8C8C8C", "#E8833A", "#FDD9BD",
           "#1F1F1F", "#A8A8A8", "#B86223", "#C4C4C4", "#FBC79F"]
DAYS_FULL = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
HAXIS = alt.Axis(labelExpr="datum.value + 'h'", title=None)
ROUND = dict(cornerRadiusTopLeft=3, cornerRadiusTopRight=3)

multi_year = data["date"].dt.isocalendar()["year"].nunique() > 1


def wlabel(ws):
    ic = pd.Timestamp(ws).isocalendar()
    return f"W{ic[1]:02d}" + (f" '{str(ic[0])[2:]}" if multi_year else "")


def daily_frame(df):
    days = pd.date_range(df["date"].min(), df["date"].max())
    d = df.groupby("date").agg(hours=("hours", "sum"), target=("daily_target_h", "max")).reindex(days).rename_axis("date").reset_index()
    d["hours"] = d["hours"].fillna(0)
    d["target"] = d["target"].ffill().bfill()
    return d


data["week_label"] = data["week_start"].map(wlabel)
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

st.title("📚 ML Education Overview")

# ---------- global filters ----------
all_sprints = list(data.groupby("sprint")["date"].min().sort_values().index)
dmin, dmax = data["date"].min().date(), data["date"].max().date()
fc1, fc2, fc3 = st.columns(3)
rng = fc1.date_input("Date range (since – to)", (dmin, dmax), min_value=dmin, max_value=dmax)
sel_sprints = fc2.multiselect("Sprint", all_sprints)
sel_acts = fc3.multiselect("Activity", sorted(data["activity"].unique()))
rng = tuple(rng) if isinstance(rng, (tuple, list)) else (rng,)
d0, d1 = rng[0], (rng[1] if len(rng) > 1 else dmax)
fd = data[(data["date"] >= pd.Timestamp(d0)) & (data["date"] <= pd.Timestamp(d1))]
if sel_sprints:
    fd = fd[fd["sprint"].isin(sel_sprints)]
if sel_acts:
    fd = fd[fd["activity"].isin(sel_acts)]
if fd.empty:
    st.warning("No sessions match the selected filters.")
    st.stop()

week_order = [wlabel(w) for w in sorted(fd["week_start"].unique())]
sprint_order = list(fd.groupby("sprint")["date"].min().sort_values().index)
act_order = list(fd.groupby("activity")["hours"].sum().sort_values(ascending=False).index)
act_scale = alt.Scale(domain=act_order, range=[PALETTE[i % len(PALETTE)] for i in range(len(act_order))])

dd = daily_frame(fd)
wkd = fd.groupby("week_start").agg(hours=("hours", "sum"), target=("weekly_target_h", "max"))
done_w = wkd[(wkd.index < this_week) & wkd["target"].notna()]
on_w, n_w = int((done_w["hours"] >= done_w["target"]).sum()), len(done_w)
done_d = dd[(dd["date"] < today) & dd["target"].notna()]
on_d, n_d = int((done_d["hours"] >= done_d["target"]).sum()), len(done_d)

tab_o, tab_g, tab_s, tab_j = st.tabs(["📊 Overview", "🗓️ Weekly Grid", "🎓 Education", "💼 Job Hunting"])

# =============== OVERVIEW ===============
with tab_o:
    k = st.columns(4)
    k[0].metric("Today", fmt(h_today), f"{h_today / t_day * 100:.0f}% of target" if t_day else None)
    k[1].metric("This week", fmt(h_week), f"{h_week / t_week * 100:.0f}% of target" if t_week else None)
    k[2].metric("This month", fmt(h_month))
    k[3].metric("Current streak", f"{streak({d.date() for d in daily_all.index}, today.date())} days")
    if t_week:
        el, left = today.weekday() + 1, 7 - today.weekday()
        proj = h_week / el * 7
        st.caption(f"Week forecast: **{fmt(proj)}** at the current pace ({proj - t_week:+.1f} h vs target) · "
                   f"need **{fmt(max(t_week - h_week, 0) / left)}** per remaining day")
    st.markdown("**Selected period**")
    p = st.columns(5)
    p[0].metric("Total hours", fmt(fd["hours"].sum()))
    p[1].metric("Active days", f"{fd['date'].nunique()} of {len(dd)}")
    p[2].metric("Avg per active day", fmt(fd["hours"].sum() / fd["date"].nunique()))
    p[3].metric("Weeks on target", f"{on_w / n_w:.0%}" if n_w else "–", f"{on_w} of {n_w}" if n_w else None, delta_color="off")
    p[4].metric("Days on target", f"{on_d / n_d:.0%}" if n_d else "–", f"{on_d} of {n_d}" if n_d else None, delta_color="off")
    st.divider()

    # ---- daily hours vs target (top) ----
    st.subheader("Daily Hours vs Target")
    st.caption(f"Target met on {on_d} of {n_d} days ({on_d / n_d:.0%}) · 7-day average {fmt(dd['hours'].tail(7).mean())}" if n_d else "")
    dd["avg7"] = dd["hours"].rolling(7, min_periods=1).mean()
    bd = alt.Chart(dd).encode(x=alt.X("date:T", title=None))
    mode = st.radio("Series", ["Actual (daily)", "7-day average"], horizontal=True, label_visibility="collapsed")
    col, ttl = ("hours", "Hours") if mode.startswith("Actual") else ("avg7", "7-day avg")
    main = bd.mark_line(color=PRIMARY, strokeWidth=2.5, point=alt.OverlayMarkDef(filled=True, size=50, color=PRIMARY)).encode(
        y=alt.Y(f"{col}:Q", axis=HAXIS),
        tooltip=["date:T", alt.Tooltip(f"{col}:Q", title=ttl, format=".2f"), alt.Tooltip("target:Q", format=".1f")])
    dchart = main + bd.mark_line(color=ACCENT, strokeDash=[5, 3]).encode(y="target:Q")
    st.altair_chart(dchart.properties(height=260), use_container_width=True)
    st.caption("Line with dots: " + ("daily hours" if col == "hours" else "7-day average") + " · orange dashed: daily target")

    # ---- click filters (selection made on the previous interaction) ----
    def clicked(key, name, field):
        try:
            return {d[field] for d in st.session_state[key]["selection"].get(name, [])}
        except Exception:
            return set()

    sel_w = clicked(f"wk{rk}", "wsel", "week_label") | clicked(f"ef{rk}", "esel", "week_label")
    sel_s = clicked(f"sp{rk}", "ssel", "sprint")
    f = fd
    if sel_w:
        f = f[f["week_label"].isin(sel_w)]
    if sel_s:
        f = f[f["sprint"].isin(sel_s)]
    if f.empty:
        f = fd

    # time-of-day filter (set by clicking the cards)
    pod_key = f"pod{rk}"
    sel_p = st.session_state.get(pod_key, set())

    def by_pod(df):
        if not sel_p:
            return df
        out = df[df["part_of_day"].str.strip().str.title().isin(sel_p)]
        return df if out.empty else out

    def toggle_pod(name):
        st.session_state[pod_key] = st.session_state.get(pod_key, set()) ^ {name}

    fp = by_pod(fd)

    # ---- weekly stacked by activity ----
    st.subheader(f"Weekly Study Hours vs {fmt(t_week)} Target" if t_week else "Weekly Study Hours")
    st.caption((f"Target met in {on_w} of {n_w} completed weeks ({on_w / n_w:.0%}) · " if n_w else "")
               + f"average {fmt(wkd['hours'].mean())} per week · click a bar to filter the sections below")
    wk = fp.groupby(["week_label", "activity"], as_index=False)["hours"].sum()
    wk_tot = wk.groupby("week_label", as_index=False)["hours"].sum()
    wk_tot["label"] = wk_tot["hours"].map(fmt)
    wsel = alt.selection_point(name="wsel", fields=["week_label"])
    x = alt.X("week_label:N", sort=week_order, title=None, axis=alt.Axis(labelAngle=0))
    bars = alt.Chart(wk).mark_bar(**ROUND).encode(
        x=x, y=alt.Y("hours:Q", axis=HAXIS),
        color=alt.Color("activity:N", scale=act_scale, legend=alt.Legend(orient="top", title=None)),
        opacity=alt.condition(wsel, alt.value(1), alt.value(0.35)),
        tooltip=["week_label", "activity", alt.Tooltip("hours:Q", format=".2f")])
    lbl = alt.Chart(wk_tot).mark_text(dy=-8, fontWeight="bold", color=FG).encode(x=x, y="hours:Q", text="label:N")
    layers = bars + lbl
    if t_week:
        layers += alt.Chart(pd.DataFrame({"y": [t_week]})).mark_rule(color=ACCENT, strokeDash=[6, 4], strokeWidth=2).encode(y="y:Q")
    ev1 = st.altair_chart(layers.add_params(wsel).properties(height=300), use_container_width=True,
                          on_select="rerun", selection_mode="wsel", key=f"wk{rk}")

    if sel_w or sel_s or sel_p:
        a, b = st.columns([5, 1])
        a.info("Sections below filtered by: " + ", ".join(sorted(sel_w, key=lambda v: week_order.index(v) if v in week_order else 0) + sorted(sel_s) + sorted(sel_p)))
        if b.button("Clear selection"):
            st.session_state["reset"] += 1
            st.rerun()

    # ---- time of day ----
    st.subheader("Time of Day Rhythm")
    pod = f.assign(p=f["part_of_day"].str.strip().str.title()).groupby("p")["hours"].sum()
    tot = max(f["hours"].sum(), 1e-9)
    names = ["Morning", "Afternoon", "Evening", "Night"]
    peak = max(names, key=lambda n: pod.get(n, 0))
    st.caption(f"Peak period: {peak} ({pod.get(peak, 0) / tot:.0%} of study time) · click a card to filter, click again to remove")
    EMOJI = {"Morning": "🌅", "Afternoon": "☀️", "Evening": "🌆", "Night": "🌙"}
    for col, n in zip(st.columns(4), names):
        col.button(
            f"{EMOJI[n]} {n}\n\n**{fmt(pod.get(n, 0))}**\n\n{pod.get(n, 0) / tot * 100:.0f}% of time",
            key=f"podbtn_{n}", on_click=toggle_pod, args=(n,), use_container_width=True,
            type="primary" if n in sel_p else "secondary",
            disabled=not pod.get(n, 0) and n not in sel_p)
    f = by_pod(f)

    # ---- sprint + effort ----
    c1, c2 = st.columns([2, 3])
    with c1:
        st.subheader("Study Hours by Sprint")
        sp = fp.groupby("sprint", as_index=False)["hours"].sum()
        sp["label"] = sp["hours"].map(fmt)
        best = sp.loc[sp["hours"].idxmax()]
        st.caption(f"Highest output: {best['sprint']} ({best['label']}) · click a bar to filter")
        ssel = alt.selection_point(name="ssel", fields=["sprint"])
        xs = alt.X("sprint:N", sort=sprint_order, title=None, axis=alt.Axis(labelAngle=0))
        b2 = alt.Chart(sp).mark_bar(color=PRIMARY, **ROUND).encode(
            x=xs, y=alt.Y("hours:Q", axis=HAXIS), opacity=alt.condition(ssel, alt.value(1), alt.value(0.35)),
            tooltip=["sprint", "label"])
        l2 = alt.Chart(sp).mark_text(dy=-8, fontWeight="bold", color=FG).encode(x=xs, y="hours:Q", text="label:N")
        ev2 = st.altair_chart((b2 + l2).add_params(ssel).properties(height=260), use_container_width=True,
                              on_select="rerun", selection_mode="ssel", key=f"sp{rk}")
    with c2:
        st.subheader("Average Effort by Week")
        ef = fp.groupby("week_label", as_index=False)["effort"].mean().dropna()
        top = ef.loc[ef["effort"].idxmax()] if len(ef) else None
        st.caption(f"Overall average {fp['effort'].mean():.1f} / 10" + (f" · peak in {top['week_label']} ({top['effort']:.1f})" if top is not None else "") + " · click a bar to filter")
        esel = alt.selection_point(name="esel", fields=["week_label"])
        xe = alt.X("week_label:N", sort=week_order, title=None, axis=alt.Axis(labelAngle=0))
        b3 = alt.Chart(ef).mark_bar(color=SECOND, **ROUND).encode(
            x=xe, y=alt.Y("effort:Q", title=None), opacity=alt.condition(esel, alt.value(1), alt.value(0.35)),
            tooltip=["week_label", alt.Tooltip("effort:Q", format=".1f")])
        l3 = alt.Chart(ef).mark_text(dy=-8, fontWeight="bold", color=FG).encode(x=xe, y="effort:Q", text=alt.Text("effort:Q", format=".1f"))
        ev3 = st.altair_chart((b3 + l3).add_params(esel).properties(height=260), use_container_width=True,
                              on_select="rerun", selection_mode="esel", key=f"ef{rk}")

    # ---- weekday average + topics ----
    r1, r2 = st.columns(2)
    with r1:
        st.subheader("Average Hours by Weekday")
        d2 = daily_frame(f)
        g = d2.groupby(d2["date"].dt.weekday)["hours"].mean().reindex(range(7), fill_value=0)
        wd = pd.DataFrame({"weekday": DAYS_FULL, "hours": g.values})
        wd["label"] = wd["hours"].map(fmt)
        st.caption(f"Strongest day: {wd.loc[wd['hours'].idxmax(), 'weekday']} ({fmt(wd['hours'].max())}) · "
                   f"weakest: {wd.loc[wd['hours'].idxmin(), 'weekday']} ({fmt(wd['hours'].min())}) · includes days with no study")
        xw = alt.X("weekday:N", sort=DAYS_FULL, title=None, axis=alt.Axis(labelAngle=-30))
        wb = alt.Chart(wd).mark_bar(color=PRIMARY, **ROUND).encode(
            x=xw, y=alt.Y("hours:Q", axis=HAXIS),
            tooltip=["weekday", "label"])
        wl = alt.Chart(wd).mark_text(dy=-8, fontWeight="bold", color=FG).encode(x=xw, y="hours:Q", text="label:N")
        wlay = wb + wl
        if t_day:
            wlay += alt.Chart(pd.DataFrame({"y": [t_day]})).mark_rule(color=ACCENT, strokeDash=[6, 4], strokeWidth=2).encode(y="y:Q")
        st.altair_chart(wlay.properties(height=300), use_container_width=True)
    with r2:
        st.subheader("Hours by Topic")
        tp = f.groupby("topic", as_index=False)["hours"].sum().sort_values("hours", ascending=False)
        tp["label"] = tp.apply(lambda r: f"{fmt(r['hours'])} · {r['hours'] / tp['hours'].sum():.0%}", axis=1)
        order = list(tp["topic"])
        st.caption(f"Top topic: {order[0]} ({tp.iloc[0]['hours'] / tp['hours'].sum():.0%} of time)")
        yt = alt.Y("topic:N", sort=order, title=None)
        tb = alt.Chart(tp).mark_bar().encode(y=yt, x=alt.X("hours:Q", axis=HAXIS), color=alt.Color("hours:Q", scale=alt.Scale(range=["#FDD9BD", "#B86223"]), legend=None), tooltip=["topic", "label"])
        tt = alt.Chart(tp).mark_text(align="left", dx=4, color=FG).encode(y=yt, x="hours:Q", text="label:N")
        st.altair_chart((tb + tt).properties(height=max(200, 44 * len(tp))), use_container_width=True)

# =============== WEEKLY GRID (unchanged, all data) ===============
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
                tds += (f'<td style="background:rgba({PRGB},{0.15 + 0.65 * h / cap:.2f});border-radius:8px;'
                        f'padding:10px 4px;font-weight:600">{fmt(h)}</td>')
            else:
                tds += '<td style="background:rgba(128,128,128,.12);border-radius:8px;padding:10px 4px;opacity:.6">–</td>'
        ok = t_week and total >= t_week
        pill = f"background:rgba({PRGB},.45)" if ok else "background:rgba(128,128,128,.15)"
        rows += (f'<tr><td style="text-align:left;font-weight:700">{wlabel(w)}</td>{tds}'
                 f'<td><span style="{pill};border-radius:8px;padding:5px 10px;font-weight:600">{fmt(total)}</span></td></tr>')
    head_cells = "".join(f'<th style="opacity:.6;font-weight:600">{d}</th>' for d in ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"])
    st.markdown(
        f'<table style="width:100%;border-collapse:separate;border-spacing:6px 8px;text-align:center;font-family:monospace">'
        f'<tr><th style="text-align:left;opacity:.6">WEEK</th>{head_cells}<th style="opacity:.6">TOTAL</th></tr>{rows}</table>',
        unsafe_allow_html=True)


# =============== EDUCATION ===============
M1, M2, M3 = "Модуль 1. Анализ данных с помощью SQL", "Модуль 2. Анализ данных с помощью Python", "Модуль 3. Классические алгоритмы в машинном обучении"
M4, M5 = "Модуль 4. Расширенные подходы машинного обучения и нейросети", "Модуль 5. Автоматизация и внедрение модели в продакшен"
ONB, DIP, BR, END = "Онбординг", "Дипломный спринт", "Перерыв", "Завершение обучения"
PS = "Проект спринта"
FIN = "Итоговый проект модуля"
ROWS = [  # (sprint number or None for a break, topic, start, end)
    (0, "Онбординг, Основы SQL", "22.10.26", "25.10.26"),
    (1, "Обработка данных", "26.10.26", "08.11.26"),
    (2, "Анализ данных и решение ad-hoc задач", "09.11.26", "22.11.26"),
    (3, "Итоговый проект модуля", "23.11.26", "06.12.26"),
    (None, "Основы работы с ИИ", "07.12.26", "13.12.26"),
    (4, "Предобработка данных в Python", "14.12.26", "27.12.26"),
    (5, "Исследовательский анализ данных и визуализация с Python", "28.12.26", "17.01.27"),
    (6, "Инструменты разработки и основы ООП", "18.01.27", "31.01.27"),
    (7, "Итоговый проект модуля", "01.02.27", "14.02.27"),
    (None, "ИИ для профессиональных задач", "15.02.27", "21.02.27"),
    (8, "Подготовка данных для машинного обучения", "22.02.27", "07.03.27"),
    (9, "Первые модели и оценка качества", "08.03.27", "21.03.27"),
    (10, "Продвинутые линейные модели и регуляризация", "22.03.27", "04.04.27"),
    (11, "Нелинейные модели и деревья решений", "05.04.27", "18.04.27"),
    (12, "Ансамблевые методы", "19.04.27", "02.05.27"),
    (None, "", "03.05.27", "09.05.27"),
    (13, "Продвинутый отбор признаков и интерпретация предсказаний модели", "10.05.27", "23.05.27"),
    (14, "Обучение без учителя", "24.05.27", "06.06.27"),
    (15, "Введение в нейронные сети и основы PyTorch", "07.06.27", "20.06.27"),
    (16, "Рекуррентные нейросети и трансформерные модели", "21.06.27", "04.07.27"),
    (17, "Итоговый проект модуля", "05.07.27", "18.07.27"),
    (None, "", "19.07.27", "25.07.27"),
    (18, "Построение ML-пайплайнов и оркестрация", "26.07.27", "08.08.27"),
    (19, "Разработка веб-сервисов на базе REST API", "09.08.27", "22.08.27"),
    (20, "Контейнеризация веб-сервисов", "23.08.27", "05.09.27"),
    (21, "A/B-тестирование и мониторинг модели", "06.09.27", "19.09.27"),
    (22, "Итоговый проект модуля", "20.09.27", "03.10.27"),
    (None, "", "04.10.27", "10.10.27"),
    (23, "Дипломный проект", "11.10.27", "24.10.27"),
    (None, "Запись в Карьерный трек", "25.10.27", "08.11.27"),  # last row = end of program
]
WORK = {2: "Проект: Секреты Темнолесья", 3: "Проект: E-commerce", 5: "Проект: Рынок общественного питания",
        7: "Анализ лояльности пользователей Яндекс Афиши", 17: FIN, 22: FIN, 23: "Дипломная работа"}


def module_of(n):
    return ONB if n == 0 else M1 if n <= 3 else M2 if n <= 7 else M3 if n <= 12 else M4 if n <= 17 else M5 if n <= 22 else DIP


PLAN, nb = [], 0
for idx, (n, topic, a, b) in enumerate(ROWS):
    if n is not None:
        PLAN.append((module_of(n), n, f"Sprint {n}", topic, None, WORK.get(n, PS if 4 <= n <= 21 else ""), a, b, "sprint"))
    elif idx == len(ROWS) - 1:
        PLAN.append((END, None, "Завершение", topic, None, "", a, b, "final"))
    else:
        nb += 1
        PLAN.append((BR, None, f"Перерыв {nb}", topic, None, "", a, b, "break"))
plan = pd.DataFrame(PLAN, columns=["module", "num", "title", "topics", "weeks", "work", "start", "end", "kind"])
for c in ["start", "end"]:
    plan[c] = pd.to_datetime(plan[c], format="%d.%m.%y")
_d = (plan["end"] - plan["start"]).dt.days + 1
plan["weeks"] = (_d / 7).where(_d % 7 == 0)  # whole weeks only
plan["end_x"] = plan["end"] + pd.Timedelta(days=1)
plan["status"] = plan.apply(lambda r: "done" if r["end"] < today else ("current" if r["start"] <= today else "upcoming"), axis=1)


def plan_label(r):
    t = (f"S{int(r['num'])} · {r['topics']}" if r["kind"] == "sprint" else f"{r['title']} · {r['topics']}").strip(" ·")
    return t if len(t) <= 72 else t[:71] + "…"


plan["label"] = plan.apply(plan_label, axis=1)
spr = plan[(plan["kind"] == "sprint") & (plan["num"] >= 1)]
p_start, p_end = plan["start"].min(), plan["end"].max()
prog = min(max((today - p_start) / (p_end + pd.Timedelta(days=1) - p_start), 0), 1)
cur = plan[plan["status"] == "current"]
nxt = plan[(plan["work"] != "") & (plan["end"] >= today)].head(1)
dip_end = plan.loc[plan["module"] == DIP, "end"].iloc[0]

with tab_s:
    st.subheader("Education: 23 Sprints to Diploma")
    st.caption(f"{p_start:%d %b %Y} – {p_end:%d %b %Y} · 5 modules, 5 breaks, diploma sprint and career track entry")
    k = st.columns(4)
    k[0].metric("Overall progress", f"{prog:.0%}", f"{(today - p_start).days} of {(p_end - p_start).days + 1} days", delta_color="off")
    k[1].metric("Sprints completed", f"{int((spr['status'] == 'done').sum())} of {len(spr)}")
    if len(cur):
        c0 = cur.iloc[0]
        k[2].metric("Current stage", c0["title"], f"{(c0['end'] - today).days + 1} days left", delta_color="off")
    else:
        k[2].metric("Current stage", "Completed" if today > p_end else "Not started")
    k[3].metric("Diploma deadline", f"{dip_end:%d %b %y}", f"{(dip_end - today).days} days left", delta_color="off")
    if len(cur):
        st.caption(f"Now: **{cur.iloc[0]['topics'] or cur.iloc[0]['title']}**" + (f" · next deliverable: **{nxt.iloc[0]['work']}** (due {nxt.iloc[0]['end']:%d %b %y})" if len(nxt) else ""))

    st.markdown("**Progress by module**")
    mods = [m for m in [M1, M2, M3, M4, M5, DIP]]
    mc = st.columns(len(mods))
    for col, m in zip(mc, mods):
        g = plan[plan["module"] == m]
        a, b = g["start"].min(), g["end"].max()
        pr = min(max((today - a) / (b + pd.Timedelta(days=1) - a), 0), 1)
        col.caption(m.split(".")[0])
        col.progress(float(pr), text=f"{pr:.0%}")
        col.caption(f"{a:%d %b} – {b:%d %b %y}")

    st.markdown("**Sprint timeline**")
    st.caption("Solid bars: completed · outlined: in progress · faded: upcoming · orange line: today")
    colors = {M1: PALETTE[0], M2: PALETTE[1], M3: PALETTE[2], M4: PALETTE[3], M5: PALETTE[4], DIP: PALETTE[5],
              ONB: PALETTE[7], BR: NEUTRAL, END: PALETTE[7]}
    order = list(plan["label"])
    gx = alt.X("start:T", title=None, axis=alt.Axis(format="%b '%y", orient="top", labelAngle=0, tickCount=dict(interval="month", step=2)))
    gy = alt.Y("label:N", sort=order, title=None, axis=alt.Axis(labelLimit=460))
    gantt = alt.Chart(plan).mark_bar(cornerRadius=3, height=15).encode(
        x=gx, x2="end_x:T", y=gy,
        color=alt.Color("module:N", scale=alt.Scale(domain=list(colors), range=list(colors.values())),
                        legend=alt.Legend(orient="bottom", title=None, columns=3, labelLimit=330)),
        opacity=alt.Opacity("status:N", scale=alt.Scale(domain=["done", "current", "upcoming"], range=[1, 1, 0.45]), legend=None),
        stroke=alt.condition("datum.status == 'current'", alt.value(FG), alt.value(None)),
        strokeWidth=alt.condition("datum.status == 'current'", alt.value(2), alt.value(0)),
        tooltip=[alt.Tooltip("title:N", title="Stage"), alt.Tooltip("topics:N", title="Topics"), alt.Tooltip("work:N", title="Deliverable"),
                 alt.Tooltip("weeks:Q", title="Weeks"), alt.Tooltip("start:T", title="Start", format="%d.%m.%y"),
                 alt.Tooltip("end:T", title="End", format="%d.%m.%y"), alt.Tooltip("module:N", title="Module")])
    now = alt.Chart(pd.DataFrame({"t": [today]})).mark_rule(color=ACCENT, strokeWidth=2).encode(x="t:T")
    st.altair_chart((gantt + now).properties(height=22 * len(plan) + 20), use_container_width=True)

    with st.expander("Sprint plan details"):
        tbl = plan[["module", "title", "topics", "weeks", "work", "start", "end", "status"]].copy()
        tbl["start"], tbl["end"] = tbl["start"].dt.strftime("%d.%m.%y"), tbl["end"].dt.strftime("%d.%m.%y")
        tbl.columns = ["Module", "Sprint", "Topics", "Weeks", "Deliverable", "Start", "End", "Status"]
        st.dataframe(tbl, hide_index=True, use_container_width=True)


# =============== JOB HUNTING ===============
STAGES = ["Applied", "Screening HR", "Tech Interview", "Manager Interview", "Final", "Offer"]  # earliest -> latest
STAGE_RANK = {s.lower(): i for i, s in enumerate(STAGES)}
STAGE_CANON = {s.lower(): s for s in STAGES}
INTERVIEW = STAGE_RANK["tech interview"]  # first interview stage; counts toward "interviews"
JOB_COLS = "application_date, company, position, country, city, source, stage, status, salary_eur_gross, comments"


def get_jobs_cfg() -> dict:
    try:
        if "jobs" in st.secrets:
            return dict(st.secrets["jobs"])
    except Exception:
        pass
    return {}


def to_num(v):
    s = str(v).replace("\u00a0", "").replace(" ", "")
    s = re.sub(r"(?<=\d),(?=\d{3}\b)", "", s)  # 50,000 -> 50000
    m = re.search(r"\d+(?:[.,]\d+)?", s)
    return float(m.group().replace(",", ".")) if m else None


@st.cache_data(ttl=300, show_spinner="Loading job data...")
def load_jobs(jcfg: dict, sheet_id) -> pd.DataFrame:
    if "csv_url" in jcfg:
        import csv

        import requests

        r = requests.get(str(jcfg["csv_url"]).strip(), timeout=30, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        r.encoding = "utf-8"
        values = list(csv.reader(io.StringIO(r.text)))
    else:
        import gspread
        from google.oauth2.service_account import Credentials

        creds = Credentials.from_service_account_info(dict(st.secrets["gcp_service_account"]), scopes=SCOPES)
        values = gspread.authorize(creds).open_by_key(sheet_id).worksheet(jcfg.get("worksheet", "Jobs")).get_all_values()
    width = max((len(r) for r in values), default=0)
    values = [list(r) + [""] * (width - len(r)) for r in values]
    for i, row in enumerate(values[:15]):
        cols = [norm(c) for c in row]
        if "application_date" in cols and "company" in cols:
            df = pd.DataFrame(values[i + 1 :], columns=cols)
            return df.loc[:, [c for c in df.columns if c]]  # drops the "№" column
    raise RuntimeError("Could not find a header row containing 'application_date' and 'company'.")


def prepare_jobs(raw: pd.DataFrame) -> pd.DataFrame:
    j = raw.copy()
    j["application_date"] = pd.to_datetime(j["application_date"], dayfirst=True, errors="coerce")
    j = j.dropna(subset=["application_date"])
    j = j[j["company"].astype(str).str.strip() != ""]
    j["application_date"] = j["application_date"].dt.normalize()
    for c in ["company", "position", "country", "city", "source", "stage", "status", "comments"]:
        j[c] = j[c].astype(str).str.strip() if c in j else ""
    for c in ["source", "country", "city"]:
        j[c] = j[c].replace("", "—")
    j["stage"] = j["stage"].map(lambda v: STAGE_CANON.get(v.lower(), v or "Applied"))
    j["status"] = j["status"].str.title().replace("", "Active")
    j["rank"] = j["stage"].str.lower().map(STAGE_RANK).fillna(0).astype(int)
    j.loc[j["status"] == "Offer", "rank"] = STAGE_RANK["offer"]
    j["salary_eur_gross"] = j["salary_eur_gross"].map(to_num) if "salary_eur_gross" in j else None
    j["week_start"] = j["application_date"] - pd.to_timedelta(j["application_date"].dt.weekday, unit="D")
    j["days_ago"] = (today - j["application_date"]).dt.days
    return j


def render_jobs():
    jcfg = get_jobs_cfg()
    if not jcfg:
        st.info("Add a `[jobs]` block to Secrets (with `csv_url` or `worksheet`) to enable this tab.")
        st.caption(f"Expected columns: {JOB_COLS}")
        return
    try:
        jobs = prepare_jobs(load_jobs(jcfg, cfg.get("id")))
    except Exception as e:
        st.error(f"Could not load job data: {e}")
        st.caption(f"Expected columns: {JOB_COLS}")
        return
    if jobs.empty:
        st.warning("No applications logged yet.")
        return

    target = float(jcfg.get("weekly_target", 10))
    n = len(jobs)
    this_wk = int((jobs["week_start"] == this_week).sum())
    active = int((jobs["status"] == "Active").sum())
    interviews = int((jobs["rank"] >= INTERVIEW).sum())
    offers = int((jobs["rank"] >= STAGE_RANK["offer"]).sum())
    responded = int(((jobs["rank"] >= 1) | (jobs["status"] == "Rejected")).sum())

    st.subheader("Job Hunting Overview")
    k = st.columns(5)
    k[0].metric("Applications", n)
    k[1].metric("This week", this_wk, f"{this_wk / target * 100:.0f}% of {target:.0f} target", delta_color="off")
    k[2].metric("Active", active)
    k[3].metric("Response rate", f"{responded / n:.0%}", f"{responded} of {n}", delta_color="off")
    k[4].metric("Interview rate", f"{interviews / n:.0%}", f"{interviews} interviews · {offers} offers", delta_color="off")
    sal = jobs["salary_eur_gross"].dropna()
    if len(sal):
        st.caption(f"Salary (EUR gross, {len(sal)} postings): median **{sal.median():,.0f}** · range {sal.min():,.0f} – {sal.max():,.0f}")
    st.divider()

    c1, c2 = st.columns(2)
    with c1:
        st.subheader("Application Funnel")
        fun = pd.DataFrame({"stage": STAGES, "count": [int((jobs["rank"] >= i).sum()) for i in range(len(STAGES))]})
        fun["label"] = fun["count"].astype(str)
        yf = alt.Y("stage:N", sort=STAGES, title=None)
        fb = alt.Chart(fun).mark_bar(color=PRIMARY, **ROUND).encode(y=yf, x=alt.X("count:Q", title=None), tooltip=["stage", "count"])
        ft = alt.Chart(fun).mark_text(align="left", dx=4, color=FG, fontWeight="bold").encode(y=yf, x="count:Q", text="label:N")
        st.altair_chart((fb + ft).properties(height=280), use_container_width=True)
    with c2:
        st.subheader("Applications per Week")
        weeks = pd.date_range(jobs["week_start"].min(), this_week, freq="7D")
        wk = jobs.groupby("week_start").size().reindex(weeks, fill_value=0).rename_axis("week_start").reset_index(name="applications")
        wk["week"] = wk["week_start"].map(wlabel)
        xw = alt.X("week:N", sort=list(wk["week"]), title=None, axis=alt.Axis(labelAngle=0))
        wb = alt.Chart(wk).mark_bar(color=SECOND, **ROUND).encode(x=xw, y=alt.Y("applications:Q", title=None), tooltip=["week", "applications"])
        wt = alt.Chart(wk).mark_text(dy=-8, color=FG, fontWeight="bold").encode(x=xw, y="applications:Q", text="applications:Q")
        rule = alt.Chart(pd.DataFrame({"y": [target]})).mark_rule(color=ACCENT, strokeDash=[6, 4], strokeWidth=2).encode(y="y:Q")
        st.altair_chart((wb + wt + rule).properties(height=280), use_container_width=True)

    c3, c4 = st.columns(2)
    with c3:
        st.subheader("Results by Source")
        src = jobs.groupby("source").agg(applications=("company", "size"), interviews=("rank", lambda s: int((s >= INTERVIEW).sum()))).reset_index()
        src = src.melt("source", var_name="metric", value_name="count")
        order = list(jobs["source"].value_counts().index)
        sc = alt.Chart(src).mark_bar(**ROUND).encode(
            x=alt.X("source:N", sort=order, title=None, axis=alt.Axis(labelAngle=-20)), xOffset="metric:N",
            y=alt.Y("count:Q", title=None),
            color=alt.Color("metric:N", scale=alt.Scale(domain=["applications", "interviews"], range=[PRIMARY, ACCENT]), legend=alt.Legend(orient="top", title=None)),
            tooltip=["source", "metric", "count"])
        st.altair_chart(sc.properties(height=280), use_container_width=True)
    with c4:
        st.subheader("Current Status")
        stt = jobs["status"].value_counts().rename_axis("status").reset_index(name="count")
        sb = alt.Chart(stt).mark_bar(**ROUND).encode(
            x=alt.X("status:N", sort=list(stt["status"]), title=None, axis=alt.Axis(labelAngle=0)), y=alt.Y("count:Q", title=None),
            color=alt.Color("status:N", scale=alt.Scale(range=PALETTE), legend=None), tooltip=["status", "count"])
        st.altair_chart(sb.properties(height=280), use_container_width=True)

    st.subheader("Applications by Country")
    ct = jobs.groupby("country").agg(applications=("company", "size"), interviews=("rank", lambda s: int((s >= INTERVIEW).sum()))).reset_index()
    ct = ct.melt("country", var_name="metric", value_name="count")
    corder = list(jobs["country"].value_counts().index)
    cb = alt.Chart(ct).mark_bar(**ROUND).encode(
        x=alt.X("country:N", sort=corder, title=None, axis=alt.Axis(labelAngle=-20)), xOffset="metric:N", y=alt.Y("count:Q", title=None),
        color=alt.Color("metric:N", scale=alt.Scale(domain=["applications", "interviews"], range=[PRIMARY, ACCENT]), legend=alt.Legend(orient="top", title=None)),
        tooltip=["country", "metric", "count"])
    st.altair_chart(cb.properties(height=260), use_container_width=True)

    st.subheader("Waiting for a Response")
    st.caption("Active applications, oldest first. Good candidates for a follow-up.")
    wt_df = jobs[jobs["status"] == "Active"].sort_values("application_date")
    if wt_df.empty:
        st.caption("No active applications.")
    else:
        t = wt_df[["company", "position", "country", "stage", "application_date", "days_ago"]].copy()
        t["application_date"] = t["application_date"].dt.strftime("%d.%m.%y")
        t.columns = ["Company", "Position", "Country", "Stage", "Applied", "Days waiting"]
        st.dataframe(t, hide_index=True, use_container_width=True)

    with st.expander("All applications"):
        t = jobs.sort_values("application_date", ascending=False).drop(columns=["rank", "week_start", "days_ago", "week", "month"], errors="ignore").copy()
        t["application_date"] = t["application_date"].dt.strftime("%d.%m.%y")
        st.dataframe(t, hide_index=True, use_container_width=True)


with tab_j:
    render_jobs()