"""Smart Room Energy Waste Detector (no camera / no OpenCV).

Core rule from the slides: a room at or below THRESHOLD % occupancy is wasting
energy; waste kW = load kW x (100 - occupancy%) / 100.
"""
import html
import io
import numpy as np
import pandas as pd
import streamlit as st

HOURS = list(range(8, 18))  # 8:00 to 17:00, one step per hour


# ------------------------------------------------------------------ logic ---
def waste_fraction(occ, threshold, rule):
    """Fraction of a room's load that is wasted. occ in % (array-like)."""
    occ = np.asarray(occ, dtype=float)
    base = (100.0 - occ) / 100.0
    if rule == "Strict (slide rule)":
        return np.where(occ <= threshold, base, 0.0)
    # Smooth: waste fades to zero as occupancy approaches the threshold
    fade = np.clip((threshold - occ) / max(threshold, 1e-9), 0.0, 1.0)
    return base * fade


def confirmed_low(occ_matrix, threshold, n_steps):
    """True where occupancy has been <= threshold for >= n_steps in a row."""
    low = np.asarray(occ_matrix) <= threshold
    out = np.zeros_like(low, dtype=bool)
    for i, row in enumerate(low):
        run = 0
        for j, v in enumerate(row):
            run = run + 1 if v else 0
            out[i, j] = run >= n_steps
    return out


def simulate_matrix(n_rooms, seed, n_cols=len(HOURS)):
    rng = np.random.default_rng(seed)
    low = rng.random((n_rooms, n_cols)) < 0.35
    occ = np.where(low, rng.uniform(0, 25, (n_rooms, n_cols)),
                   rng.uniform(35, 95, (n_rooms, n_cols)))
    return np.round(occ, 1)


def slide_matrix(rooms):
    """Slide example: Seminar Hall 5%, CSE Lab 55%, Room 102 17.5%, any others 60%."""
    fixed = {"Seminar Hall": 5.0, "CSE Lab": 55.0, "Room 102": 17.5}
    vals = [fixed.get(r, 60.0) for r in rooms]
    return np.tile(np.array(vals).reshape(-1, 1), (1, len(HOURS)))


def waste_kw_matrix(occ, loads, threshold, rule, n_steps):
    frac = waste_fraction(occ, threshold, rule)
    if n_steps > 1:
        frac = np.where(confirmed_low(occ, threshold, n_steps), frac, 0.0)
    return frac * np.asarray(loads).reshape(-1, 1)


def predict_next_day(history, k):
    """history: days x rooms x hours. Moving average of the last k days."""
    return history[-k:].mean(axis=0)


def payback(cost_per_room, n_rooms, saving_per_room_day, days_per_year, efficiency):
    invest = cost_per_room * n_rooms
    yearly = saving_per_room_day * n_rooms * days_per_year * efficiency
    months = invest / (yearly / 12) if yearly > 0 else float("inf")
    return invest, yearly, months


def auto_action_log(occ_row, load, threshold, rule, n_steps, tariff):
    """Simulate AC state changes after low occupancy and when occupancy recovers."""
    log, off, run, saved = [], False, 0, 0.0
    for h, p in zip(HOURS, occ_row):
        run = run + 1 if p <= threshold else 0
        if not off and run >= n_steps:
            off = True
            log.append((f"{h}:00", "Simulated AC OFF", round(saved, 1)))
        elif off and p > threshold:
            off = False
            log.append((f"{h}:00", "Simulated AC ON (people back)", round(saved, 1)))
        if off:
            saved += float(waste_fraction(p, threshold, rule)) * load * tariff
    return log, saved


# ------------------------------------------------------------------- UI -----
def heat_html(df, threshold):
    cells = ["<table style='border-collapse:collapse;font-size:13px'>",
             "<tr><th></th>" + "".join(f"<th style='padding:4px 8px'>{html.escape(str(c))}</th>" for c in df.columns) + "</tr>"]
    for room, row in df.iterrows():
        tds = ""
        for v in row:
            bad = v <= threshold
            bg = "#f8b4b4" if bad else "#b7e4c7"
            tds += f"<td style='background:{bg};color:#111;padding:4px 8px;text-align:center'>{v:.0f}%</td>"
        cells.append(f"<tr><td style='padding:4px 8px;font-weight:600'>{html.escape(str(room))}</td>{tds}</tr>")
    cells.append("</table>")
    return "".join(cells)


def main():
    st.set_page_config(page_title="Smart Room Energy Waste Detector", page_icon="⚡", layout="wide")
    st.title("⚡ Smart Room Energy Waste Detector")
    st.caption("Rule-based detection, timetable checks, illustrative prediction, and a planning scenario. "
               "Occupancy is simulated or entered through a static CSV upload; no live sensor is connected.")

    # ---- sidebar settings
    with st.sidebar:
        st.header("Settings")
        tariff = st.number_input("Tariff (Rs/kWh)", 1.0, 30.0, 7.0, 0.5)
        hours_day = st.number_input("Hours/day (slide method)", 1, 24, 8)
        days_year = st.number_input("Working days/year", 1, 366, 300)
        co2_factor = st.number_input("CO2e factor (kg/kWh, assumption)", 0.0, 2.0, 0.82, 0.01)
        threshold = st.slider("Waste threshold (% occupancy)", 5, 60, 30)
        rule = st.radio("Rule", ["Strict (slide rule)", "Smooth (no cliff)"])
        n_break = st.slider("Short-break filter (steps in a row)", 1, 4, 1,
                            help="1 = off. 2 means a room must stay low for 2 hours before it counts.")
        st.header("Occupancy source")
        source = st.selectbox("Source", ["Slide example", "Random simulation", "CSV upload"])
        if "seed" not in st.session_state:
            st.session_state.seed = 7
        if source == "Random simulation" and st.button("Re-roll"):
            st.session_state.seed += 1

    # ---- rooms
    st.subheader("1. Rooms")
    default_rooms = pd.DataFrame({"Room": ["Seminar Hall", "CSE Lab", "Room 102"],
                                  "Load_kW": [20.0, 11.0, 8.0],
                                  "Capacity": [200, 60, 40]})
    rooms = st.data_editor(default_rooms, num_rows="dynamic", key="rooms")
    rooms = rooms.dropna(subset=["Room", "Load_kW"]).copy()
    rooms["Capacity"] = rooms["Capacity"].fillna(50).clip(lower=1)
    rooms = rooms[rooms["Room"].astype(str).str.strip() != ""].reset_index(drop=True)
    if rooms.empty:
        st.warning("Add at least one room.")
        return
    rooms["Room"] = rooms["Room"].astype(str).str.strip()
    rooms["Load_kW"] = pd.to_numeric(rooms["Load_kW"], errors="coerce").fillna(0).clip(lower=0)
    if rooms["Room"].duplicated().any():
        st.error("Room names must be unique. Rename the duplicates in the table above.")
        return
    names, loads = rooms["Room"].tolist(), rooms["Load_kW"].astype(float).to_numpy()

    # ---- occupancy matrix
    if source == "Slide example":
        occ = slide_matrix(names)
    elif source == "Random simulation":
        occ = simulate_matrix(len(names), st.session_state.seed)
    else:
        up = st.file_uploader("CSV with columns Room, Hour, Occupancy (or People)", type="csv")
        st.download_button("Download sample CSV",
                           pd.DataFrame({"Room": names[0:1] * len(HOURS), "Hour": HOURS,
                                         "Occupancy": [10, 12, 55, 60, 70, 20, 15, 65, 70, 25]}
                                        ).to_csv(index=False), "sample_occupancy.csv")
        if up is None:
            st.info("Upload a CSV to continue. Showing the slide example meanwhile.")
            occ = slide_matrix(names)
        else:
            try:
                raw = pd.read_csv(up)
            except pd.errors.EmptyDataError:
                st.error("The uploaded CSV is empty.")
                return
            except pd.errors.ParserError:
                st.error("The uploaded CSV could not be parsed. Check its rows and delimiters.")
                return
            raw.columns = [c.strip().title() for c in raw.columns]
            has_room_hour = {"Room", "Hour"} <= set(raw.columns)
            has_measure = "Occupancy" in raw.columns or "People" in raw.columns
            if not has_room_hour or not has_measure:
                st.error("CSV needs Room and Hour, plus Occupancy or People columns.")
                return
            raw["Room"] = raw["Room"].astype("string").str.strip()
            raw["Hour"] = pd.to_numeric(raw["Hour"], errors="coerce")
            if "Occupancy" not in raw.columns:
                raw["People"] = pd.to_numeric(raw["People"], errors="coerce")
                cap = rooms.set_index("Room")["Capacity"]
                raw["Occupancy"] = raw["People"] / raw["Room"].map(cap).fillna(50) * 100
            else:
                raw["Occupancy"] = pd.to_numeric(raw["Occupancy"], errors="coerce")
            invalid_rows = raw[["Room", "Hour", "Occupancy"]].isna().any(axis=1)
            if invalid_rows.any():
                st.warning(f"Skipped {int(invalid_rows.sum())} CSV row(s) with missing or invalid values.")
                raw = raw.loc[~invalid_rows]
            if raw.empty:
                st.error("The CSV has no valid occupancy rows to analyze.")
                return
            pv = raw.pivot_table(index="Room", columns="Hour", values="Occupancy", aggfunc="mean")
            pv = pv.reindex(index=names, columns=HOURS)
            missing_rooms = [r for r in names if pv.loc[r].isna().all()]
            if missing_rooms:
                st.warning("No data in the CSV for: " + ", ".join(missing_rooms)
                           + ". Those rooms are treated as 60% occupied.")
            if pv.drop(index=missing_rooms).isna().any().any():
                st.warning("Some hours (8 to 17) are missing in the CSV. They are filled with that room's average.")
            pv = pv.apply(lambda r: r.fillna(r.mean() if r.notna().any() else 60), axis=1)
            occ = pv.to_numpy(dtype=float).clip(0, 100)

    # ---- manual override for the selected hour (capacity-based)
    st.subheader("2. Estimate for one selected hour")
    hour = st.select_slider("Hour", options=HOURS, value=10)
    col = HOURS.index(hour)
    now = occ[:, col].copy()
    with st.expander("Enter people count instead (capacity-based override)"):
        for i, r in enumerate(names):
            cap = int(rooms.loc[i, "Capacity"])
            if st.checkbox(f"Override {r}", key=f"ov{i}"):
                ppl = st.number_input(f"People in {r} (capacity {cap})", 0, cap * 2, 0, key=f"pp{i}")
                now[i] = min(100.0, ppl / cap * 100)
    frac_now = waste_fraction(now, threshold, rule)
    kw_now = frac_now * loads
    rs_hr = kw_now.sum() * tariff
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Modeled avoidable load", f"{kw_now.sum():.1f} kW")
    c2.metric("Estimated cost / hour", f"Rs {rs_hr:.2f}")
    c3.metric(f"Illustrative cost / day ({hours_day} h)", f"Rs {rs_hr * hours_day:,.2f}")
    c4.metric("Estimated CO2e / day*", f"{kw_now.sum() * hours_day * co2_factor:.1f} kg")
    st.caption("*Calculated from modeled load and the assumed CO2e factor; not measured emissions or reductions.")
    now_df = pd.DataFrame({"Room": names, "Occupancy %": now.round(1), "Modeled load (kW)": kw_now.round(1),
                           "Estimated Rs/hr": (kw_now * tariff).round(2)})
    st.dataframe(now_df, hide_index=True)

    st.markdown("**Priority checks** (highest modeled cost first)")
    todo = now_df.sort_values("Estimated Rs/hr", ascending=False)
    shown = False
    for _, r in todo.iterrows():
        if r["Estimated Rs/hr"] > 0:
            shown = True
            st.write(f"🔴 **{r['Room']}**: {r['Occupancy %']}% occupied; modeled cost is "
                     f"Rs {r['Estimated Rs/hr']:.2f}/hr. Verify occupancy and the timetable, then review "
                     "AC/lights with facilities staff.")
    if not shown:
        st.success("No room crosses the selected occupancy rule in this demo snapshot.")

    # ---- full-day numbers
    kw_mat = waste_kw_matrix(occ, loads, threshold, rule, n_break)
    rs_room_day = kw_mat.sum(axis=1) * tariff  # 1 h per step
    tabs = st.tabs(["Heatmap", "Timetable check", "Prediction (demo)", "Auto-action simulation",
                    "Savings scenario", "Report"])

    # Heatmap + timeline
    with tabs[0]:
        grid = pd.DataFrame(occ, index=names, columns=[f"{h}:00" for h in HOURS])
        st.markdown(heat_html(grid, threshold), unsafe_allow_html=True)
        st.caption(f"Red = at or below {threshold}% full. Green = fine.")
        tl = pd.DataFrame({"Estimated Rs/hour": kw_mat.sum(axis=0) * tariff}, index=[f"{h}:00" for h in HOURS])
        st.markdown("**Modeled cost by hour**")
        st.bar_chart(tl)
        if n_break > 1:
            st.caption(f"Short-break filter on: only {n_break}+ hours in a row are counted.")

    # Timetable
    with tabs[1]:
        st.write("Enter each room's classes. Estimate the upper-bound load if a room remains powered on while unscheduled.")
        tt_default = pd.DataFrame({"Room": [names[0]] * 1 + [names[min(1, len(names) - 1)]] * 1,
                                   "Start": [10, 9], "End": [12, 13]})
        tt = st.data_editor(tt_default, num_rows="dynamic", key="tt")
        powered = st.multiselect("Rooms left powered ON all day", names, default=names)
        rows = []
        for i, r in enumerate(names):
            slots = tt[tt["Room"] == r].dropna()
            scheduled = {h for _, s in slots.iterrows() for h in range(int(s["Start"]), int(s["End"]))}
            idle_on = [h for h in HOURS if h not in scheduled] if r in powered else []
            rows.append({"Room": r, "Class hours": len([h for h in HOURS if h in scheduled]),
                         "Idle hours still ON": len(idle_on),
                         "Modeled kWh/day": round(len(idle_on) * loads[i], 1),
                         "Modeled Rs/day": round(len(idle_on) * loads[i] * tariff, 2)})
        tdf = pd.DataFrame(rows)
        st.dataframe(tdf, hide_index=True)
        st.metric("Timetable-based estimate", f"Rs {tdf['Modeled Rs/day'].sum():,.2f}/day")
        st.caption("Upper-bound scenario assuming the entered full load stays on while the room is unscheduled. "
                   "It uses a timetable, not sensor or meter readings.")

    # Prediction
    with tabs[2]:
        st.write("A moving average over simulated history illustrates a possible hourly occupancy forecast. "
                 "It does not control AC or predict from measured campus history.")
        k = st.slider("Days in moving average", 2, 10, 5)
        n_days = 14
        base = occ
        rng = np.random.default_rng(42)
        hist = np.clip(base[None, :, :] + rng.normal(0, 8, (n_days, *base.shape)), 0, 100)
        pred = predict_next_day(hist, k)
        pdf = pd.DataFrame(pred.round(0), index=names, columns=[f"{h}:00" for h in HOURS])
        st.markdown("**Predicted occupancy tomorrow**")
        st.markdown(heat_html(pdf, threshold), unsafe_allow_html=True)
        plan = []
        for i, r in enumerate(names):
            hrs = [f"{h}:00" for h, p in zip(HOURS, pred[i]) if p <= threshold]
            if hrs:
                plan.append(f"🕐 **{r}**: simulated forecast is low at {', '.join(hrs)}. "
                            "Verify the timetable before considering an HVAC change.")
        st.write("\n\n".join(plan) if plan else "No room is predicted to be empty tomorrow.")
        st.caption("Demo only: the 14-day history is simulated around today's pattern, so this shows how the "
                   "method works, not measured accuracy. Static daily data is needed to judge it.")

    # Auto-action
    with tabs[3]:
        n_act = st.slider("Simulate AC OFF after N low hours in a row", 1, 4, 2)
        total = 0.0
        for i, r in enumerate(names):
            log, saved = auto_action_log(occ[i], loads[i], threshold, rule, n_act, tariff)
            total += saved
            st.markdown(f"**{r}**: simulated cost avoided Rs {saved:,.2f}")
            if log:
                st.dataframe(pd.DataFrame(log, columns=["Time", "Action", "Modeled cost (Rs)"]),
                             hide_index=True)
            else:
                st.caption("No action triggered.")
        st.metric("Simulated cost avoided", f"Rs {total:,.2f}")
        st.caption("Simulation only; no device command is sent. Real control would require a separately "
                   "integrated smart plug or relay.")

    # Savings
    with tabs[4]:
        cost = st.number_input("Sensor + relay cost per room (Rs)", 0, 100000, 1500, 100)
        campus = st.number_input("Rooms in the whole campus", 1, 10000, 100)
        eff = st.slider("Share of modeled load potentially avoided (%)", 10, 100, 70) / 100
        per_room_day = float(rs_room_day.mean())
        invest, yearly, months = payback(cost, campus, per_room_day, days_year, eff)
        a, b, c = st.columns(3)
        a.metric("Illustrative investment", f"Rs {invest:,.0f}")
        b.metric("Modeled annual savings", f"Rs {yearly:,.0f}")
        c.metric("Scenario payback", "No modeled saving" if months == float("inf") else f"{months:.1f} months")
        st.caption(f"Scenario based on modeled Rs {per_room_day:,.2f} per room per day, scaled to {campus} rooms "
                   f"and an assumed {eff:.0%} realization rate. This is not a forecast or confirmed saving.")

    # Report
    with tabs[5]:
        rep = pd.DataFrame({
            "Room": names, "Load_kW": loads,
            "Modeled_kWh_day": kw_mat.sum(axis=1).round(1),
            "Modeled_Rs_day": rs_room_day.round(2),
            "Modeled_Rs_year": (rs_room_day * days_year).round(2),
            "Estimated_CO2e_kg_day": (kw_mat.sum(axis=1) * co2_factor).round(1)})
        st.dataframe(rep, hide_index=True)
        buf = io.StringIO()
        rep.to_csv(buf, index=False)
        st.download_button("Download daily report (CSV)", buf.getvalue(), "energy_waste_report.csv")

    st.divider()
    st.caption("Limits: occupancy is simulated or uploaded as a static CSV; power loads and emissions factors "
               "are assumptions. Next steps could include validated sensors and separately integrated controls.")


if __name__ == "__main__":
    main()
