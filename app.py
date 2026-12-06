import random

import pandas as pd
import streamlit as st

st.set_page_config(page_title="Smart Room Energy Waste Detector", page_icon="⚡", layout="wide")

# ---------------- sample data (% of room full, hours 8 to 17) ----------------
HOURS = list(range(8, 18))
SAMPLE = {
    "Seminar Hall": [0, 2, 5, 5, 30, 0, 0, 60, 45, 10],
    "CSE Lab":      [20, 50, 62, 70, 55, 8, 60, 65, 40, 10],
    "Room 102":     [10, 15, 18, 20, 35, 0, 25, 30, 50, 5],
}


# ---------------- the rule from the slides ----------------
def waste_kw(power, occ, threshold):
    """Empty or under-used room (at or below threshold) wastes power x (1 - occupancy)."""
    if pd.isna(occ) or occ > threshold:
        return 0.0
    return power * (1 - occ / 100)


# ---------------- title and sidebar settings ----------------
st.title("⚡ Smart Room Energy Waste Detector")
st.caption("Finds rooms that run AC and lights at full power while almost empty.")

st.sidebar.header("Settings")
tariff = st.sidebar.number_input("Tariff (Rs/kWh)", 1.0, 30.0, 7.0, 0.5)
hours_day = st.sidebar.number_input("Hours per day", 1, 24, 8)
threshold = st.sidebar.slider("Waste threshold (% occupancy)", 5, 60, 30)
source = st.sidebar.selectbox("Occupancy source", ["Slide example", "Random simulation", "CSV upload"])

# ---------------- 1. rooms table ----------------
st.header("1. Rooms")
rooms_df = st.data_editor(
    pd.DataFrame({"Room": list(SAMPLE), "Load_kW": [20.0, 11.0, 8.0], "Capacity": [200, 60, 40]}),
    num_rows="dynamic", hide_index=True, width="stretch",
)
rooms_df = rooms_df.dropna(subset=["Room", "Load_kW"])
rooms_df["Capacity"] = rooms_df["Capacity"].fillna(50).clip(lower=1)
if rooms_df.empty:
    st.info("Add at least one room.")
    st.stop()
names = rooms_df["Room"].tolist()
power = dict(zip(rooms_df["Room"], rooms_df["Load_kW"]))
capacity = dict(zip(rooms_df["Room"], rooms_df["Capacity"]))

# ---------------- occupancy table: rows = rooms, columns = hours ----------------
if source == "Random simulation":
    if "rand" not in st.session_state or st.sidebar.button("New random data"):
        st.session_state.rand = {}
    for r in names:
        if r not in st.session_state.rand:
            st.session_state.rand[r] = [random.randint(0, 100) for _ in HOURS]
    occ_table = pd.DataFrame({r: st.session_state.rand[r] for r in names}, index=HOURS).T
elif source == "CSV upload":
    st.sidebar.download_button("Download sample CSV",
        "Room,Hour,Occupancy\n" + "\n".join(f"{r},{h},{v}" for r, vals in SAMPLE.items() for h, v in zip(HOURS, vals)),
        "sample.csv")
    file = st.sidebar.file_uploader("CSV with columns Room, Hour, Occupancy", type="csv")
    if file is None:
        st.info("Upload a CSV to use your own data. Showing the slide example for now.")
        occ_table = pd.DataFrame({r: SAMPLE.get(r, [50] * len(HOURS)) for r in names}, index=HOURS).T
    else:
        try:
            df = pd.read_csv(file)
            df.columns = [c.strip().title() for c in df.columns]
            occ_table = df.pivot_table(index="Room", columns="Hour", values="Occupancy")
            occ_table = occ_table.reindex(index=names, columns=HOURS)
        except Exception:
            st.error("Could not read the CSV. It needs the columns: Room, Hour, Occupancy.")
            st.stop()
else:
    occ_table = pd.DataFrame({r: SAMPLE.get(r, [50] * len(HOURS)) for r in names}, index=HOURS).T
st.caption("Occupancy is sample or uploaded data. No live sensor is connected.")

# ---------------- 2. result for one hour ----------------
st.header("2. Result for one hour")
hour = st.slider("Hour of the day", 8, 17, 10)
occ_now = occ_table[hour].to_dict()

with st.expander("Enter people count instead of %"):
    if st.checkbox("Use people count"):
        for r in names:
            start = 0 if pd.isna(occ_now[r]) else int(round(occ_now[r] * capacity[r] / 100))
            people = st.number_input(f"People in {r}", 0, 2000, start, key=f"p_{r}_{hour}")
            occ_now[r] = min(100.0, people / capacity[r] * 100)

rows = []
for r in names:
    w = waste_kw(power[r], occ_now[r], threshold)
    if pd.isna(occ_now[r]):
        status = "No data"
    elif w > 0:
        status = "🔴 Waste"
    else:
        status = "🟢 Efficient"
    rows.append({"Room": r, "Occupancy %": occ_now[r], "Waste kW": round(w, 1),
                 "Rs/hr": round(w * tariff), "Status": status, "_w": w})
result = pd.DataFrame(rows)

total_kw = result["_w"].sum()
cost_hr = total_kw * tariff
c1, c2, c3 = st.columns(3)
c1.metric("Total waste", f"{total_kw:.1f} kW")
c2.metric("Cost per hour", f"Rs {cost_hr:,.0f}")
c3.metric(f"Cost per day ({hours_day} hrs)", f"Rs {cost_hr * hours_day:,.0f}")
st.dataframe(result.drop(columns="_w"), hide_index=True, width="stretch")

wasting = result[result["_w"] > 0].sort_values("_w", ascending=False)
if wasting.empty:
    st.success("No waste at this hour. All rooms are above the threshold.")
else:
    st.error(f"{' and '.join(wasting['Room'])} {'is' if len(wasting) == 1 else 'are'} "
             f"wasting Rs {cost_hr:,.0f} every hour.")

# ---------------- 3. what to do ----------------
st.header("3. What to do now")
for _, row in wasting.iterrows():
    st.warning(f"{row['Room']} is only {row['Occupancy %']:.0f}% full. "
               f"Switch off AC and lights to save about Rs {row['Rs/hr']:.0f} per hour.")
if wasting.empty:
    st.write("Nothing to do right now.")

# ---------------- 4. charts for the whole day ----------------
st.header("4. Whole day")
st.subheader("Heatmap (red = at or below threshold, green = efficient)")
heat = occ_table.copy()
heat.columns = [f"{h:02d}:00" for h in HOURS]
st.dataframe(
    heat.style.format("{:.0f}", na_rep="-").map(
        lambda v: "" if pd.isna(v) else ("background-color:#f4b6b6" if v <= threshold else "background-color:#b7e4c7")),
    width="stretch",
)

st.subheader("Waste cost per hour (Rs)")
cost_by_hour = pd.Series(
    [sum(waste_kw(power[r], occ_table.loc[r, h], threshold) for r in names) * tariff for h in HOURS],
    index=[f"{h:02d}:00" for h in HOURS],
)
st.bar_chart(cost_by_hour)
