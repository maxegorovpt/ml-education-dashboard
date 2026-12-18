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


@st.cache_data(ttl=300, show_spinner="Loading data from Google Sheets...")
def load_raw(cfg: dict) -> pd.DataFrame:
    if "csv_url" in cfg:
        # Mode A: sheet published to the web as CSV (no Google Cloud needed)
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
        df = pd.read_csv(io.StringIO(r.text), dtype=str, keep_default_na=False)
        df.columns = [norm(c) for c in df.columns]
    else:
        # Mode B: private sheet read through a free service account
        import gspread
        from google.oauth2.service_account import Credentials

        creds = Credentials.from_service_account_info(
            dict(st.secrets["gcp_service_account"]), scopes=SCOPES
        )
        ws = gspread.authorize(creds).open_by_key(cfg["id"]).worksheet(cfg.get("worksheet", "Sheet1"))
        values = ws.get_all_values()
        df = pd.DataFrame(values[1:], columns=[norm(c) for c in values[0]])
    return df.loc[:, [c for c in df.columns if c]]  # drop unnamed columns (e.g. "№")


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

# ---------- KPIs (always use all data) ----------
daily_all = data.groupby("date").agg(hours=("hours", "sum"), target=("daily_target_h", "max"))
weekly_all = data.groupby("week_start").agg(hours=("hours", "sum"), target=("weekly_target_h", "max"))

h_today = daily_all["hours"].get(today, 0.0)
t_today = daily_all["target"].dropna().iloc[-1] if daily_all["target"].notna().any() else None
h_week = weekly_all["hours"].get(week_start, 0.0)
t_week = weekly_all["target"].dropna().iloc[-1] if weekly_all["target"].notna().any() else None
h_month = data.loc[
    (data["date"].dt.year == today.year) & (data["date"].dt.month == today.month), "hours"
].sum()
cur_streak = streak({d.date() for d in daily_all.index}, today.date())

st.title("📚 Study Dashboard")
k1, k2, k3, k4, k5 = st.columns(5)
k1.metric("Today", f"{h_today:.1f} h", f"{h_today / t_today * 100:.0f}% of target" if t_today else None)
k2.metric("This week", f"{h_week:.1f} h", f"{h_week / t_week * 100:.0f}% of target" if t_week else None)
k3.metric("This month", f"{h_month:.1f} h")
k4.metric("Streak", f"{cur_streak} days")
k5.metric("Avg effort", f"{data['effort'].mean():.1f}")

# ---------- weekly forecast ----------
if t_week:
    days_elapsed = today.weekday() + 1
    days_left = 7 - today.weekday()  # includes today
    projection = h_week / days_elapsed * 7
    needed = max(t_week - h_week, 0) / days_left
    f1, f2, f3 = st.columns(3)
    f1.metric("Projected week total", f"{projection:.1f} h", f"{projection - t_week:+.1f} h vs target")
    f2.metric("Needed per remaining day", f"{needed:.1f} h")
    f3.progress(min(h_week / t_week, 1.0), text=f"Weekly target: {h_week:.1f} / {t_week:.1f} h")

st.divider()

# ---------- filters (apply to charts below) ----------
c1, c2, c3 = st.columns(3)
dmin, dmax = data["date"].min().date(), data["date"].max().date()
rng = c1.date_input("Date range", (max(dmin, dmax - timedelta(days=90)), dmax), min_value=dmin, max_value=dmax)
sprints = c2.multiselect("Sprint", sorted(data["sprint"].unique()))
topics = c3.multiselect("Topic", sorted(data["topic"].unique()))

f = data.copy()
if isinstance(rng, tuple) and len(rng) == 2:
    f = f[(f["date"] >= pd.Timestamp(rng[0])) & (f["date"] <= pd.Timestamp(rng[1]))]
if sprints:
    f = f[f["sprint"].isin(sprints)]
if topics:
    f = f[f["topic"].isin(topics)]
if f.empty:
    st.info("No data for the selected filters.")
    st.stop()

# ---------- daily trend ----------
st.subheader("Daily hours vs target")
days = pd.date_range(f["date"].min(), f["date"].max())
daily = (
    f.groupby("date").agg(hours=("hours", "sum"), target=("daily_target_h", "max"))
    .reindex(days).rename_axis("date").reset_index()
)
daily["hours"] = daily["hours"].fillna(0)
daily["target"] = daily["target"].ffill()
daily["avg7"] = daily["hours"].rolling(7, min_periods=1).mean()

base = alt.Chart(daily).encode(x=alt.X("date:T", title=None))
chart = (
    base.mark_bar(opacity=0.7).encode(y=alt.Y("hours:Q", title="Hours"), tooltip=["date:T", alt.Tooltip("hours:Q", format=".2f")])
    + base.mark_line(color="#e45756", strokeDash=[5, 3]).encode(y="target:Q")
    + base.mark_line(color="#f58518").encode(y="avg7:Q")
)
st.altair_chart(chart.properties(height=280), use_container_width=True)
st.caption("Bars: hours per day · red dashed: daily target · orange: 7-day average")

# ---------- weekly trend ----------
st.subheader("Weekly hours vs target")
wk = f.groupby("week_start").agg(hours=("hours", "sum"), target=("weekly_target_h", "max")).reset_index()
wbase = alt.Chart(wk).encode(x=alt.X("week_start:T", title=None))
wchart = wbase.mark_bar(opacity=0.7).encode(y="hours:Q") + wbase.mark_line(color="#e45756", point=True).encode(y="target:Q")
st.altair_chart(wchart.properties(height=240), use_container_width=True)

# ---------- breakdowns ----------
st.subheader("Breakdowns")
b1, b2, b3 = st.columns(3)


def breakdown(col: str, container):
    s = f.groupby(col, observed=True)["hours"].sum().reset_index().sort_values("hours", ascending=False)
    ch = alt.Chart(s).mark_bar().encode(
        y=alt.Y(f"{col}:N", sort="-x", title=None), x=alt.X("hours:Q", title="Hours"),
        tooltip=[col, alt.Tooltip("hours:Q", format=".1f")],
    )
    container.markdown(f"**By {col.replace('_', ' ')}**")
    container.altair_chart(ch.properties(height=max(120, 28 * len(s))), use_container_width=True)


breakdown("topic", b1)
breakdown("activity", b2)
breakdown("part_of_day", b3)

# ---------- consistency heatmap ----------
st.subheader("Consistency heatmap")
heat = f.groupby(["week_start", "weekday"], observed=True)["hours"].sum().reset_index()
heat["week"] = heat["week_start"].dt.strftime("%d %b")
hm = alt.Chart(heat).mark_rect().encode(
    x=alt.X("week:N", sort=alt.SortField("week_start"), title="Week starting"),
    y=alt.Y("weekday:N", sort=WEEKDAYS, title=None),
    color=alt.Color("hours:Q", scale=alt.Scale(scheme="greens"), title="Hours"),
    tooltip=["week", "weekday", alt.Tooltip("hours:Q", format=".1f")],
)
st.altair_chart(hm.properties(height=220), use_container_width=True)

# ---------- effort ----------
st.subheader("Effort analysis")
e1, e2 = st.columns(2)
eff_pod = f.groupby("part_of_day")["effort"].mean().reset_index()
e1.markdown("**Average effort by part of day**")
e1.altair_chart(
    alt.Chart(eff_pod).mark_bar().encode(x=alt.X("part_of_day:N", title=None), y=alt.Y("effort:Q", title="Avg effort")).properties(height=240),
    use_container_width=True,
)
e2.markdown("**Effort vs session duration**")
e2.altair_chart(
    alt.Chart(f.dropna(subset=["effort"])).mark_circle(size=60, opacity=0.5).encode(
        x=alt.X("hours:Q", title="Session hours"), y=alt.Y("effort:Q", title="Effort"),
        tooltip=["date:T", "topic", "activity", "hours", "effort"],
    ).properties(height=240),
    use_container_width=True,
)

# ---------- sprint table ----------
st.subheader("Sprints")
sp = f.groupby("sprint").agg(
    start=("date", "min"), end=("date", "max"), sessions=("hours", "size"),
    hours=("hours", "sum"), avg_effort=("effort", "mean"),
).reset_index()
sp["active_days"] = sp["sprint"].map(f.groupby("sprint")["date"].nunique())
sp["hours_per_active_day"] = sp["hours"] / sp["active_days"]
for c in ["start", "end"]:
    sp[c] = sp[c].dt.date
st.dataframe(sp.round(2), use_container_width=True, hide_index=True)

with st.expander("Raw data"):
    st.dataframe(f.drop(columns=["week_start"]), use_container_width=True)