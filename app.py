# Author: Dr. Prasanna Kakunje : AI assisted
# Therapy Booking Pro — Streamlit (single-file app)
# ------------------------------------------------------------
# This build includes:
# - Agent Mode with robust date parsing (today/tomorrow/next Monday/27 Oct 2025 etc.)
# - 15-minute turnover (cleaning buffer) after each session (configurable)
# - Export schedule for a single day or date range (CSV)
# - Unique keys for widgets to prevent DuplicateWidgetID
# ------------------------------------------------------------

import os
import re
import streamlit as st
import sqlite3
import pandas as pd
from datetime import datetime, date, time, timedelta
from dateutil import parser
import json
import io
import uuid
import zipfile

APP_TITLE = "Kakunje Therapy Booking Pro"
DEFAULT_SLOT_MIN = 15
DEFAULT_DAY_START = "08:30"
DEFAULT_DAY_END = "20:30"
DB_PATH = os.getenv("TBP_DB_PATH", "therapy_booking_pro.db")

# -----------------------------
# Utilities
# -----------------------------


def uid(n=8):
    return str(uuid.uuid4()).replace("-", "")[:n]


def parse_time_str(tstr: str) -> time:
    if isinstance(tstr, time):
        return tstr
    return parser.parse(str(tstr)).time()


def parse_date_str(dstr: str) -> date:
    if isinstance(dstr, date):
        return dstr
    return parser.parse(str(dstr)).date()


def timestr(t: time) -> str:
    return f"{t.hour:02d}:{t.minute:02d}"


def overlap(a_start: time, a_end: time, b_start: time, b_end: time) -> bool:
    return (a_start < b_end) and (b_start < a_end)


def round_down_to_slot(dt: datetime, slot_min: int) -> datetime:
    m = (dt.minute // slot_min) * slot_min
    return dt.replace(minute=m, second=0, microsecond=0)


def list_str_to_list(s: str):
    if s is None or str(s).strip() == "":
        return []
    return [x.strip() for x in str(s).split(",") if x.strip()]


def parse_equipment_requirements(s: str):
    """Format: "Shirodhara Pot:1, Heater:1" -> dict{name:count}"""
    req = {}
    if not s:
        return req
    parts = [p.strip() for p in str(s).split(",") if p.strip()]
    for p in parts:
        if ":" in p:
            name, cnt = p.split(":", 1)
            try:
                req[name.strip()] = int(cnt)
            except Exception:
                req[name.strip()] = 1
        else:
            req[p] = 1
    return req


# -----------------------------
# DB Layer
# -----------------------------


def get_conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_conn()
    cur = conn.cursor()
    # Settings
    cur.execute(
        """
    CREATE TABLE IF NOT EXISTS settings(
        key TEXT PRIMARY KEY,
        value TEXT
    );
    """
    )
    # Patients
    cur.execute(
        """
    CREATE TABLE IF NOT EXISTS patients(
        id TEXT PRIMARY KEY,
        name TEXT,
        phone TEXT,
        gender TEXT,
        notes TEXT
    );
    """
    )
    # Therapists
    cur.execute(
        """
    CREATE TABLE IF NOT EXISTS therapists(
        id TEXT PRIMARY KEY,
        name TEXT,
        gender TEXT,
        shift_start TEXT,
        shift_end TEXT,
        active INTEGER DEFAULT 1
    );
    """
    )
    cur.execute(
        """
    CREATE TABLE IF NOT EXISTS therapist_skill(
        therapist_id TEXT,
        skill TEXT,
        PRIMARY KEY(therapist_id, skill),
        FOREIGN KEY(therapist_id) REFERENCES therapists(id)
    );
    """
    )
    # Rooms
    cur.execute(
        """
    CREATE TABLE IF NOT EXISTS rooms(
        id TEXT PRIMARY KEY,
        name TEXT,
        room_type TEXT,
        active INTEGER DEFAULT 1
    );
    """
    )
    cur.execute(
        """
    CREATE TABLE IF NOT EXISTS room_capability(
        room_id TEXT,
        therapy_name TEXT,
        PRIMARY KEY(room_id, therapy_name),
        FOREIGN KEY(room_id) REFERENCES rooms(id)
    );
    """
    )
    # Equipment
    cur.execute(
        """
    CREATE TABLE IF NOT EXISTS equipment(
        id TEXT PRIMARY KEY,
        name TEXT UNIQUE,
        quantity_total INTEGER
    );
    """
    )
    cur.execute(
        """
    CREATE TABLE IF NOT EXISTS room_equipment(
        room_id TEXT,
        equipment_name TEXT,
        quantity_available INTEGER,
        PRIMARY KEY(room_id, equipment_name),
        FOREIGN KEY(room_id) REFERENCES rooms(id)
    );
    """
    )
    # Therapies
    cur.execute(
        """
    CREATE TABLE IF NOT EXISTS therapies(
        id TEXT PRIMARY KEY,
        name TEXT UNIQUE,
        duration_min INTEGER,
        therapists_required INTEGER,
        gender_required TEXT, -- any/male/female
        allowed_room_types TEXT,
        required_equipment TEXT -- "Name:2, Other:1"
    );
    """
    )
    # Bookings
    cur.execute(
        """
    CREATE TABLE IF NOT EXISTS bookings(
        id TEXT PRIMARY KEY,
        date TEXT,
        start_time TEXT,
        end_time TEXT,
        patient_id TEXT,
        therapy_id TEXT,
        room_id TEXT,
        therapist_ids TEXT,
        status TEXT DEFAULT 'confirmed',
        notes TEXT
    );
    """
    )
    # Leaves & Holidays
    cur.execute(
        """
    CREATE TABLE IF NOT EXISTS leaves(
        id TEXT PRIMARY KEY,
        therapist_id TEXT,
        date TEXT,
        start_time TEXT,
        end_time TEXT,
        reason TEXT
    );
    """
    )
    cur.execute(
        """
    CREATE TABLE IF NOT EXISTS holidays(
        date TEXT PRIMARY KEY,
        name TEXT
    );
    """
    )
    # Audit
    cur.execute(
        """
    CREATE TABLE IF NOT EXISTS audit(
        id TEXT PRIMARY KEY,
        ts TEXT,
        actor TEXT,
        action TEXT,
        payload TEXT
    );
    """
    )
    conn.commit()

    # Defaults
    def get_setting(k):
        r = cur.execute("SELECT value FROM settings WHERE key=?", (k,)).fetchone()
        return None if r is None else r[0]

    if get_setting("slot_minutes") is None:
        cur.execute(
            "INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",
            ("slot_minutes", str(DEFAULT_SLOT_MIN)),
        )
    if get_setting("day_start") is None:
        cur.execute(
            "INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",
            ("day_start", DEFAULT_DAY_START),
        )
    if get_setting("day_end") is None:
        cur.execute(
            "INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",
            ("day_end", DEFAULT_DAY_END),
        )
    if get_setting("turnover_minutes") is None:
        cur.execute(
            "INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",
            ("turnover_minutes", "15"),
        )
    conn.commit()

    # Seed sample data if empty
    def table_empty(t):
        n = cur.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        return n == 0

    if table_empty("therapists"):
        therapists = [
            ("T1", "Anita", "female", "08:30", "17:30", 1),
            ("T2", "Bhavna", "female", "10:00", "19:00", 1),
            ("T3", "Chetan", "male", "09:00", "18:00", 1),
            ("T4", "Deepak", "male", "08:30", "16:30", 1),
        ]
        cur.executemany("INSERT INTO therapists VALUES(?,?,?,?,?,?)", therapists)
        skills = [
            ("T1", "Abhyanga"),
            ("T1", "Shirodhara"),
            ("T1", "Pizhichil"),
            ("T2", "Abhyanga"),
            ("T2", "Kizhi"),
            ("T3", "Abhyanga"),
            ("T3", "Pizhichil"),
            ("T3", "Kati Basti"),
            ("T4", "Shirodhara"),
            ("T4", "Abhyanga"),
        ]
        cur.executemany("INSERT INTO therapist_skill VALUES(?,?)", skills)

    if table_empty("rooms"):
        rooms = [
            ("R1", "Room – Jal", "wet", 1),
            ("R2", "Room – Vayu", "dry", 1),
            ("R3", "Room – Agni", "wet", 1),
        ]
        cur.executemany("INSERT INTO rooms VALUES(?,?,?,?)", rooms)
        caps = [
            ("R1", "Abhyanga"),
            ("R1", "Shirodhara"),
            ("R1", "Pizhichil"),
            ("R2", "Abhyanga"),
            ("R2", "Kizhi"),
            ("R2", "Kati Basti"),
            ("R3", "Abhyanga"),
            ("R3", "Shirodhara"),
        ]
        cur.executemany("INSERT INTO room_capability VALUES(?,?)", caps)

    if table_empty("equipment"):
        eq = [
            ("E1", "Shirodhara Pot", 2),
            ("E2", "Heater", 3),
            ("E3", "Steam Generator", 1),
        ]
        cur.executemany("INSERT INTO equipment VALUES(?,?,?)", eq)
        room_eq = [
            ("R1", "Shirodhara Pot", 1),
            ("R1", "Heater", 1),
            ("R3", "Shirodhara Pot", 1),
            ("R2", "Heater", 1),
        ]
        cur.executemany("INSERT INTO room_equipment VALUES(?,?,?)", room_eq)

    if table_empty("therapies"):
        th = [
            ("ABH", "Abhyanga", 60, 2, "any", "wet,dry", ""),
            ("SHI", "Shirodhara", 45, 1, "any", "wet", "Shirodhara Pot:1, Heater:1"),
            ("PIZ", "Pizhichil", 75, 2, "any", "wet", "Steam Generator:1"),
            ("KIZ", "Kizhi", 60, 2, "any", "dry", "Heater:1"),
            ("KAT", "Kati Basti", 45, 1, "any", "dry", ""),
        ]
        cur.executemany("INSERT INTO therapies VALUES(?,?,?,?,?,?,?)", th)

    conn.commit()
    conn.close()


# -----------------------------
# Data Access Helpers
# -----------------------------


def get_settings():
    conn = get_conn()
    df = pd.read_sql_query("SELECT * FROM settings", conn)
    conn.close()
    s = {r["key"]: r["value"] for _, r in df.iterrows()}
    return s


def set_setting(key, value):
    conn = get_conn()
    conn.execute(
        "INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (key, str(value))
    )
    conn.commit()
    conn.close()


def df_read(sql, params=()):
    conn = get_conn()
    df = pd.read_sql_query(sql, conn, params=params)
    conn.close()
    return df


def exec_sql(sql, params=()):
    conn = get_conn()
    conn.execute(sql, params)
    conn.commit()
    conn.close()


def exec_many(sql, seq):
    conn = get_conn()
    conn.executemany(sql, seq)
    conn.commit()
    conn.close()


def audit(action, payload):
    exec_sql(
        "INSERT INTO audit(id, ts, actor, action, payload) VALUES(?,?,?,?,?)",
        (
            uid(),
            datetime.now().isoformat(timespec="seconds"),
            "admin",
            action,
            json.dumps(payload),
        ),
    )


# -----------------------------
# Business Logic: Availability
# -----------------------------


def clinic_window():
    s = get_settings()
    slot = int(s.get("slot_minutes", DEFAULT_SLOT_MIN))
    day_start = parse_time_str(s.get("day_start", DEFAULT_DAY_START))
    day_end = parse_time_str(s.get("day_end", DEFAULT_DAY_END))
    turnover = int(s.get("turnover_minutes", 15))
    return slot, day_start, day_end, turnover


def is_holiday(d: date) -> bool:
    r = df_read("SELECT 1 FROM holidays WHERE date=?", (d.isoformat(),))
    return not r.empty


def therapist_on_leave(therapist_id: str, d: date, start: time, end: time) -> bool:
    q = df_read(
        "SELECT * FROM leaves WHERE therapist_id=? AND date=?",
        (therapist_id, d.isoformat()),
    )
    for _, r in q.iterrows():
        if overlap(
            parse_time_str(r["start_time"]), parse_time_str(r["end_time"]), start, end
        ):
            return True
    return False


def therapist_shift_ok(row, start: time, end: time) -> bool:
    sh = parse_time_str(row["shift_start"])
    eh = parse_time_str(row["shift_end"])
    return sh <= start and end <= eh


def therapist_busy(therapist_id: str, d: date, start: time, end: time) -> bool:
    q = df_read(
        "SELECT start_time,end_time FROM bookings WHERE date=? AND status='confirmed' AND instr(therapist_ids, ?) > 0",
        (d.isoformat(), therapist_id),
    )
    for _, r in q.iterrows():
        if overlap(
            parse_time_str(r["start_time"]), parse_time_str(r["end_time"]), start, end
        ):
            return True
    return False


def room_available(room_id: str, d: date, start: time, end: time) -> bool:
    # Apply turnover buffer to both existing and proposed bookings
    s = get_settings()
    turnover = int(s.get("turnover_minutes", 15))
    new_end_buf = (datetime.combine(d, end) + timedelta(minutes=turnover)).time()

    q = df_read(
        "SELECT start_time,end_time FROM bookings WHERE date=? AND room_id=? AND status='confirmed'",
        (d.isoformat(), room_id),
    )
    for _, r in q.iterrows():
        s0 = parse_time_str(r["start_time"])
        e0 = parse_time_str(r["end_time"])
        e0_buf = (datetime.combine(d, e0) + timedelta(minutes=turnover)).time()
        if overlap(s0, e0_buf, start, new_end_buf):
            return False
    return True


def equipment_available(
    room_id: str, d: date, start: time, end: time, req: dict
) -> bool:
    if not req:
        return True
    room_inv = df_read(
        "SELECT equipment_name, quantity_available FROM room_equipment WHERE room_id=?",
        (room_id,),
    )
    inv = {
        r["equipment_name"]: int(r["quantity_available"])
        for _, r in room_inv.iterrows()
    }
    q = df_read(
        "SELECT room_id, start_time,end_time, therapy_id FROM bookings WHERE date=? AND room_id=? AND status='confirmed'",
        (d.isoformat(), room_id),
    )
    usage = {}
    for _, r in q.iterrows():
        if overlap(
            parse_time_str(r["start_time"]), parse_time_str(r["end_time"]), start, end
        ):
            thr = df_read(
                "SELECT required_equipment FROM therapies WHERE id=?",
                (r["therapy_id"],),
            )
            if not thr.empty:
                used = parse_equipment_requirements(thr.iloc[0]["required_equipment"])
                for k, v in used.items():
                    usage[k] = usage.get(k, 0) + int(v)
    for k, v in req.items():
        usage[k] = usage.get(k, 0) + int(v)
    for k, need in usage.items():
        have = inv.get(k, 0)
        if need > have:
            return False
    return True


def therapist_skilled(therapist_id: str, therapy_name: str) -> bool:
    q = df_read(
        "SELECT 1 FROM therapist_skill WHERE therapist_id=? AND skill=?",
        (therapist_id, therapy_name),
    )
    return not q.empty


def pick_room(therapy_row, d: date, start: time, end: time):
    allowed_types = list_str_to_list(therapy_row["allowed_room_types"])
    therapy_name = therapy_row["name"]
    req_eq = parse_equipment_requirements(therapy_row["required_equipment"])
    rooms = df_read("SELECT * FROM rooms WHERE active=1")
    caps = df_read("SELECT * FROM room_capability")
    for _, rm in rooms.iterrows():
        if allowed_types and rm["room_type"] not in allowed_types:
            continue
        ok = not caps[
            (caps["room_id"] == rm["id"]) & (caps["therapy_name"] == therapy_name)
        ].empty
        if not ok:
            continue
        if room_available(rm["id"], d, start, end) and equipment_available(
            rm["id"], d, start, end, req_eq
        ):
            return rm["id"]
    return None


def therapist_gender_ok(
    therapist_gender: str, therapy_gender_required: str, patient_gender: str
) -> bool:
    r = (therapy_gender_required or "any").lower()
    if r in ("male", "female"):
        return therapist_gender.lower() == r
    if patient_gender in ("male", "female"):
        return therapist_gender.lower() == patient_gender.lower()
    return True


def pick_therapists(therapy_row, d: date, start: time, end: time, patient_gender: str):
    need = int(therapy_row["therapists_required"])
    therapy_name = therapy_row["name"]
    gender_req = (therapy_row["gender_required"] or "any").lower()
    pool = []
    th = df_read("SELECT * FROM therapists WHERE active=1")
    for _, t in th.iterrows():
        if not therapist_skilled(t["id"], therapy_name):
            continue
        if not therapist_shift_ok(t, start, end):
            continue
        if therapist_on_leave(t["id"], d, start, end):
            continue
        if therapist_busy(t["id"], d, start, end):
            continue
        if not therapist_gender_ok(t["gender"], gender_req, patient_gender):
            continue
        pool.append(t["id"])
    if len(pool) >= need:
        return pool[:need]
    if gender_req == "any" and len(pool) < need:
        pool2 = []
        for _, t in th.iterrows():
            if not therapist_skilled(t["id"], therapy_name):
                continue
            if (
                not therapist_shift_ok(t, start, end)
                or therapist_on_leave(t["id"], d, start, end)
                or therapist_busy(t["id"], d, start, end)
            ):
                continue
            pool2.append(t["id"])
        if len(pool2) >= need:
            return pool2[:need]
    return None


def suggest_next_slots(therapy_row, d: date, start_dt: datetime, patient_gender: str):
    sugg = []
    slot, day_start, day_end, turnover = clinic_window()
    cur = start_dt
    dur = int(therapy_row["duration_min"])
    attempts = 0
    while len(sugg) < 5 and attempts < 200:
        stime = cur.time()
        etime = (cur + timedelta(minutes=dur)).time()
        # ensure cleaning fits within the day
        etime_buf = (cur + timedelta(minutes=dur + turnover)).time()
        if day_start <= stime and etime_buf <= day_end:
            room_id = pick_room(therapy_row, d, stime, etime)
            t_ids = pick_therapists(therapy_row, d, stime, etime, patient_gender)
            if room_id and t_ids:
                sugg.append(timestr(stime))
        cur += timedelta(minutes=slot)
        attempts += 1
    return sugg


# -----------------------------
# Booking API
# -----------------------------


def create_patient_if_needed(name, phone, gender, notes):
    r = df_read("SELECT * FROM patients WHERE name=? AND phone=?", (name, phone))
    if not r.empty:
        return r.iloc[0]["id"]
    pid = uid()
    exec_sql(
        "INSERT INTO patients(id,name,phone,gender,notes) VALUES(?,?,?,?,?)",
        (pid, name, phone, gender, notes),
    )
    audit("patient.create", {"id": pid, "name": name})
    return pid


def create_booking(form):
    if is_holiday(form["date"]):
        return None, "Clinic holiday on selected date."
    thr = df_read("SELECT * FROM therapies WHERE name=?", (form["therapy_name"],))
    if thr.empty:
        return None, "Unknown therapy."
    trow = thr.iloc[0]
    slot, day_start, day_end, turnover = clinic_window()

    start_dt = datetime.combine(form["date"], form["start_time"])
    start_dt = round_down_to_slot(start_dt, slot)
    start = start_dt.time()
    end = (start_dt + timedelta(minutes=int(trow["duration_min"]))).time()
    end_buf = (
        start_dt + timedelta(minutes=int(trow["duration_min"]) + turnover)
    ).time()

    if not (day_start <= start and end_buf <= day_end):
        return (
            None,
            f"Time must be within {timestr(day_start)}–{timestr(day_end)} including {turnover} min turnover.",
        )

    room_id = pick_room(trow, form["date"], start, end)
    therapists = pick_therapists(trow, form["date"], start, end, form["patient_gender"])

    if not room_id or not therapists:
        alt = suggest_next_slots(trow, form["date"], start_dt, form["patient_gender"])
        msg = "No capacity at chosen time."
        if not room_id:
            msg += " No suitable room/free equipment."
        if not therapists:
            msg += " Not enough therapists available."
        if alt:
            msg += " Try: " + ", ".join(alt)
        return None, msg

    pid = create_patient_if_needed(
        form["patient_name"],
        form["patient_phone"],
        form["patient_gender"],
        form.get("patient_notes", ""),
    )
    bid = uid(12)
    exec_sql(
        """
        INSERT INTO bookings(id,date,start_time,end_time,patient_id,therapy_id,room_id,therapist_ids,status,notes)
        VALUES(?,?,?,?,?,?,?,?,?,?)
    """,
        (
            bid,
            form["date"].isoformat(),
            timestr(start),
            timestr(end),
            pid,
            trow["id"],
            room_id,
            ",".join(therapists),
            "confirmed",
            form.get("notes", ""),
        ),
    )
    audit(
        "booking.create",
        {"id": bid, "patient": form["patient_name"], "therapy": trow["name"]},
    )
    return bid, None


# -----------------------------
# UI: Shared widgets
# -----------------------------


def sidebar_master():
    st.sidebar.header("Master Actions")
    if st.sidebar.button("Download DB backup (.zip)", key="btn_backup"):
        mem = io.BytesIO()
        with zipfile.ZipFile(mem, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "manifest.json",
                json.dumps(
                    {"app": APP_TITLE, "exported_at": datetime.now().isoformat()}
                ),
            )
            with open(DB_PATH, "rb") as f:
                zf.writestr("therapy_booking_pro.db", f.read())
        st.sidebar.download_button(
            "Save backup.zip",
            mem.getvalue(),
            file_name=f"tbp_backup_{date.today().isoformat()}.zip",
            key="dl_backup",
        )

    up = st.sidebar.file_uploader(
        "Restore from backup.zip", type=["zip"], key="u_backup"
    )
    if up is not None:
        try:
            with zipfile.ZipFile(up) as zf:
                data = zf.read("therapy_booking_pro.db")
                with open(DB_PATH, "wb") as f:
                    f.write(data)
            st.sidebar.success("Database restored from backup.")
        except Exception as e:
            st.sidebar.error(f"Restore failed: {e}")

    st.sidebar.divider()
    st.sidebar.caption(
        "CSV Import/Export for each master is inside the respective tabs."
    )


# -----------------------------
# Tabs: Booking & Calendar
# -----------------------------


def tab_new_booking():
    st.subheader("➕ New Booking")
    col1, col2 = st.columns(2)
    with col1:
        pname = st.text_input("Patient/Guest Name *", key="nb_name")
        pphone = st.text_input("Phone", key="nb_phone")
        pgender = st.selectbox(
            "Patient Gender",
            ["unspecified", "male", "female"],
            index=0,
            key="nb_gender",
        )
        therapies = df_read("SELECT name FROM therapies ORDER BY name")
        tname = st.selectbox(
            "Therapy *",
            therapies["name"].tolist() if not therapies.empty else [],
            key="nb_therapy",
        )
    with col2:
        d = st.date_input("Date", value=date.today(), key="nb_date")
        s = get_settings()
        day_start = parse_time_str(s.get("day_start", DEFAULT_DAY_START))
        slot = int(s.get("slot_minutes", DEFAULT_SLOT_MIN))
        start_t = st.time_input(
            "Start time", value=day_start, step=timedelta(minutes=slot), key="nb_time"
        )
        notes = st.text_area("Notes", height=80, key="nb_notes")

    if st.button(
        "Check & Book", type="primary", width="stretch", key="nb_book"
    ):
        if not pname or not tname:
            st.error("Please fill required fields (*)")
        else:
            bid, err = create_booking(
                {
                    "patient_name": pname,
                    "patient_phone": pphone,
                    "patient_gender": pgender,
                    "therapy_name": tname,
                    "date": d,
                    "start_time": start_t,
                    "notes": notes,
                }
            )
            if err:
                st.error(err)
            else:
                st.success(f"Booked {tname} for {pname}. Booking ID: {bid}")


def build_day_grid(d: date):
    s = get_settings()
    slot = int(s.get("slot_minutes", DEFAULT_SLOT_MIN))
    day_start = parse_time_str(s.get("day_start", DEFAULT_DAY_START))
    day_end = parse_time_str(s.get("day_end", DEFAULT_DAY_END))

    rooms = df_read("SELECT * FROM rooms WHERE active=1 ORDER BY name")
    slots = []
    cur = datetime.combine(d, day_start)
    end_dt = datetime.combine(d, day_end)
    while cur <= end_dt:
        slots.append(cur.time())
        cur += timedelta(minutes=slot)

    table = pd.DataFrame({"Time": [timestr(x) for x in slots]})
    b = df_read(
        "SELECT * FROM bookings WHERE date=? AND status='confirmed'", (d.isoformat(),)
    )
    th_map = df_read("SELECT id,name FROM therapies").set_index("id")["name"].to_dict()

    for _, rm in rooms.iterrows():
        colvals = []
        rb = b[b["room_id"] == rm["id"]]
        for s_time in slots:
            cell = ""
            for _, r in rb.iterrows():
                if overlap(
                    parse_time_str(r["start_time"]),
                    parse_time_str(r["end_time"]),
                    s_time,
                    (datetime.combine(d, s_time) + timedelta(minutes=slot)).time(),
                ):
                    tname = th_map.get(r["therapy_id"], r["therapy_id"])
                    p = df_read(
                        "SELECT name FROM patients WHERE id=?", (r["patient_id"],)
                    )
                    pname = p.iloc[0]["name"] if not p.empty else ""
                    cell = f"{tname} ({pname})"
                    break
            colvals.append(cell)
        table[rm["name"]] = colvals
    return table


def tab_calendar():
    st.subheader("📅 Day Calendar")
    d = st.date_input("Select date", value=date.today(), key="cal_date")
    if is_holiday(d):
        st.warning("This day is marked as a clinic holiday.")
    table = build_day_grid(d)
    st.dataframe(table, width="stretch", height=560)

    # Quick export button for this day
    if st.button("📥 Download this day's schedule (CSV)", key="btn_export_today"):
        export_schedule(d, d)


# -----------------------------
# Tabs: Masters (CRUD)
# -----------------------------


def export_csv_button(df, filename, label):
    csv = df.to_csv(index=False).encode("utf-8")
    st.download_button(
        label, csv, file_name=filename, mime="text/csv", key=f"dl_{filename}"
    )


def import_csv_uploader(label, expected_cols, insert_fn, key):
    up = st.file_uploader(label, type=["csv"], key=key)
    if up is not None:
        try:
            df = pd.read_csv(up)
            missing = [c for c in expected_cols if c not in df.columns]
            if missing:
                st.error(f"Missing columns: {missing}")
            else:
                insert_fn(df)
                st.success("Imported.")
        except Exception as e:
            st.error(f"Import failed: {e}")


def tab_therapists():
    st.subheader("👥 Therapists")
    df = df_read("SELECT * FROM therapists")
    st.dataframe(df, width="stretch")

    with st.expander("Add / Update Therapist", expanded=False):
        col = st.columns(3)
        with col[0]:
            tid = st.text_input("ID (leave blank to auto)", key="th_id")
            name = st.text_input("Name", key="th_name")
            gender = (
                st.selectbox("Gender", ["male", "female"], key="th_gender")
                if name
                else "male"
            )
        with col[1]:
            sstart = st.text_input(
                "Shift start (HH:MM)", value="08:30", key="th_shift_start"
            )
            send = st.text_input("Shift end (HH:MM)", value="17:30", key="th_shift_end")
            active = st.checkbox("Active", value=True, key="th_active_checkbox")
        with col[2]:
            skills = st.text_input(
                "Skills (comma)", help="e.g., Abhyanga, Shirodhara", key="th_skills"
            )
            if st.button("Save Therapist", type="primary", key="btn_save_th"):
                if not name:
                    st.error("Name required")
                else:
                    if not tid:
                        tid = uid()
                    exec_sql(
                        "INSERT OR REPLACE INTO therapists(id,name,gender,shift_start,shift_end,active) VALUES(?,?,?,?,?,?)",
                        (tid, name, gender, sstart, send, 1 if active else 0),
                    )
                    exec_sql("DELETE FROM therapist_skill WHERE therapist_id=?", (tid,))
                    skill_list = list_str_to_list(skills)
                    if skill_list:
                        exec_many(
                            "INSERT OR IGNORE INTO therapist_skill(therapist_id,skill) VALUES(?,?)",
                            [(tid, s) for s in skill_list],
                        )
                    audit("therapist.save", {"id": tid, "name": name})
                    st.success("Saved.")

    with st.expander("Set Skills for an Existing Therapist", expanded=False):
        allt = df_read("SELECT id,name FROM therapists ORDER BY name")
        if not allt.empty:
            sel = st.selectbox("Therapist", allt["name"].tolist(), key="th_skill_sel")
            tid2 = allt[allt["name"] == sel]["id"].iloc[0]
            current = df_read(
                "SELECT skill FROM therapist_skill WHERE therapist_id=?", (tid2,)
            )
            curr = current["skill"].tolist() if not current.empty else []
            all_therapies = df_read("SELECT name FROM therapies ORDER BY name")[
                "name"
            ].tolist()
            new = st.multiselect(
                "Skills", options=all_therapies, default=curr, key="th_skill_list"
            )
            if st.button("Update Skills", key="btn_update_th_skills"):
                exec_sql("DELETE FROM therapist_skill WHERE therapist_id=?", (tid2,))
                exec_many(
                    "INSERT OR IGNORE INTO therapist_skill(therapist_id,skill) VALUES(?,?)",
                    [(tid2, s) for s in new],
                )
                audit("therapist.skills.update", {"id": tid2, "skills": new})
                st.success("Skills updated.")

    st.divider()
    st.caption("CSV Import/Export")
    export_csv_button(
        df_read("SELECT * FROM therapists"), "therapists.csv", "Download therapists.csv"
    )

    def insert_therapists(df_imp):
        rows = df_imp.to_dict("records")
        for r in rows:
            exec_sql(
                "INSERT OR REPLACE INTO therapists(id,name,gender,shift_start,shift_end,active) VALUES(?,?,?,?,?,?)",
                (
                    r.get("id") or uid(),
                    r["name"],
                    r["gender"],
                    r["shift_start"],
                    r["shift_end"],
                    int(r.get("active", 1)),
                ),
            )

    import_csv_uploader(
        "Import therapists.csv",
        ["name", "gender", "shift_start", "shift_end"],
        insert_therapists,
        key="imp_th",
    )


def tab_rooms():
    st.subheader("🚪 Rooms & Capabilities")
    df = df_read("SELECT * FROM rooms")
    st.dataframe(df, width="stretch")

    with st.expander("Add / Update Room", expanded=False):
        col = st.columns(3)
        with col[0]:
            rid = st.text_input("ID (auto if blank)", key="room_id")
            name = st.text_input("Room Name", key="room_name")
        with col[1]:
            rtype = st.selectbox("Room Type", ["wet", "dry"], key="room_type")
            active = st.checkbox("Active", value=True, key="room_active_checkbox")
        with col[2]:
            caps_all = df_read("SELECT name FROM therapies ORDER BY name")[
                "name"
            ].tolist()
            caps_sel = st.multiselect(
                "Capable for Therapies", caps_all, key="room_caps"
            )
            if st.button("Save Room", type="primary", key="btn_save_room"):
                if not name:
                    st.error("Name required")
                else:
                    if not rid:
                        rid = uid()
                    exec_sql(
                        "INSERT OR REPLACE INTO rooms(id,name,room_type,active) VALUES(?,?,?,?)",
                        (rid, name, rtype, 1 if active else 0),
                    )
                    exec_sql("DELETE FROM room_capability WHERE room_id=?", (rid,))
                    if caps_sel:
                        exec_many(
                            "INSERT OR IGNORE INTO room_capability(room_id, therapy_name) VALUES(?,?)",
                            [(rid, c) for c in caps_sel],
                        )
                    audit("room.save", {"id": rid, "name": name})
                    st.success("Saved.")

    with st.expander("Room Equipment", expanded=False):
        rooms = df_read("SELECT id,name FROM rooms ORDER BY name")
        eq = df_read("SELECT name FROM equipment ORDER BY name")
        if not rooms.empty and not eq.empty:
            rname = st.selectbox("Room", rooms["name"].tolist(), key="rq_room_sel")
            rid2 = rooms[rooms["name"] == rname]["id"].iloc[0]
            current = df_read("SELECT * FROM room_equipment WHERE room_id=?", (rid2,))
            current_map = {
                row["equipment_name"]: int(row["quantity_available"])
                for _, row in current.iterrows()
            }
            new_map = {}
            for _, row in eq.iterrows():
                q = st.number_input(
                    f"{row['name']} qty",
                    min_value=0,
                    value=int(current_map.get(row["name"], 0)),
                    key=f"rq_{row['name']}",
                )
                new_map[row["name"]] = q
            if st.button("Update Room Equipment", key="btn_update_room_eq"):
                exec_sql("DELETE FROM room_equipment WHERE room_id=?", (rid2,))
                ins = [(rid2, k, int(v)) for k, v in new_map.items() if int(v) > 0]
                if ins:
                    exec_many(
                        "INSERT INTO room_equipment(room_id,equipment_name,quantity_available) VALUES(?,?,?)",
                        ins,
                    )
                audit("room.equipment.update", {"room_id": rid2, "equip": new_map})
                st.success("Room equipment updated.")

    st.divider()
    st.caption("CSV Import/Export")
    export_csv_button(df_read("SELECT * FROM rooms"), "rooms.csv", "Download rooms.csv")
    export_csv_button(
        df_read("SELECT * FROM room_capability"),
        "room_capability.csv",
        "Download room_capability.csv",
    )


def tab_therapies():
    st.subheader("🧴 Therapies")
    df = df_read("SELECT * FROM therapies")
    if not df.empty:
        st.dataframe(df, width="stretch")

    with st.expander("Add / Update Therapy", expanded=False):
        col = st.columns(3)
        with col[0]:
            tid = st.text_input("ID (auto if blank)", key="thp_id")
            name = st.text_input("Therapy Name", key="thp_name")
            duration = st.number_input(
                "Duration (min)", min_value=15, step=5, value=60, key="thp_duration"
            )
        with col[1]:
            t_req = st.number_input(
                "Therapists Required", min_value=1, max_value=4, value=2, key="thp_treq"
            )
            gender_req = st.selectbox(
                "Gender Required", ["any", "male", "female"], key="thp_gender_req"
            )
        with col[2]:
            allowed = st.text_input(
                "Allowed Room Types (comma)", value="wet,dry", key="thp_allowed"
            )
            req_eq = st.text_input(
                "Required Equipment (Name:qty, ...)",
                help="e.g., Shirodhara Pot:1, Heater:1",
                key="thp_reqeq",
            )
            if st.button("Save Therapy", type="primary", key="btn_save_thp"):
                if not name:
                    st.error("Name required")
                else:
                    if not tid:
                        tid = uid()
                    exec_sql(
                        "INSERT OR REPLACE INTO therapies(id,name,duration_min,therapists_required,gender_required,allowed_room_types,required_equipment) VALUES(?,?,?,?,?,?,?)",
                        (
                            tid,
                            name,
                            int(duration),
                            int(t_req),
                            gender_req,
                            allowed,
                            req_eq,
                        ),
                    )
                    audit("therapy.save", {"id": tid, "name": name})
                    st.success("Saved.")

    st.divider()
    st.caption("CSV Export/Import")
    export_csv_button(
        df_read("SELECT * FROM therapies"), "therapies.csv", "Download therapies.csv"
    )


def tab_equipment():
    st.subheader("🧰 Equipment Inventory")
    df = df_read("SELECT * FROM equipment")
    st.dataframe(df, width="stretch")

    with st.expander("Add / Update Equipment", expanded=False):
        eid = st.text_input("ID (auto if blank)", key="eq_id")
        name = st.text_input("Equipment Name", key="eq_name")
        qty = st.number_input("Total Quantity", min_value=0, value=1, key="eq_qty")
        if st.button("Save Equipment", type="primary", key="btn_save_eq"):
            if not name:
                st.error("Name required")
            else:
                if not eid:
                    eid = uid()
                exec_sql(
                    "INSERT OR REPLACE INTO equipment(id,name,quantity_total) VALUES(?,?,?)",
                    (eid, name, int(qty)),
                )
                audit("equipment.save", {"id": eid, "name": name, "qty": int(qty)})
                st.success("Saved.")

    st.divider()
    st.caption("CSV Export/Import")
    export_csv_button(
        df_read("SELECT * FROM equipment"), "equipment.csv", "Download equipment.csv"
    )


def tab_leaves_holidays():
    st.subheader("🗓️ Leaves & Holidays")
    col1, col2 = st.columns(2)
    with col1:
        st.markdown("**Therapist Leave**")
        th = df_read("SELECT id,name FROM therapists WHERE active=1 ORDER BY name")
        if not th.empty:
            tname = st.selectbox("Therapist", th["name"].tolist(), key="lv_th")
            tid = th[th["name"] == tname]["id"].iloc[0]
            d = st.date_input("Date", value=date.today(), key="lv_date")
            s = st.time_input("Start", value=parse_time_str("09:00"), key="lv_start")
            e = st.time_input("End", value=parse_time_str("18:00"), key="lv_end")
            reason = st.text_input("Reason", value="Leave", key="lv_reason")
            if st.button("Add Leave", key="btn_add_leave"):
                exec_sql(
                    "INSERT INTO leaves(id,therapist_id,date,start_time,end_time,reason) VALUES(?,?,?,?,?,?)",
                    (uid(), tid, d.isoformat(), timestr(s), timestr(e), reason),
                )
                audit("leave.add", {"therapist_id": tid, "date": d.isoformat()})
                st.success("Leave added.")
        st.markdown("**Existing Leaves (next 30 days)**")
        ls = df_read(
            "SELECT l.id,t.name as therapist,l.date,l.start_time,l.end_time,l.reason FROM leaves l JOIN therapists t ON t.id=l.therapist_id WHERE date>=? ORDER BY date LIMIT 200",
            (date.today().isoformat(),),
        )
        st.dataframe(ls, width="stretch")

    with col2:
        st.markdown("**Clinic Holidays**")
        hd = st.date_input("Holiday date", value=date.today(), key="hd_date")
        hname = st.text_input("Holiday name", value="Holiday", key="hd_name")
        if st.button("Add Holiday", key="btn_add_holiday"):
            exec_sql(
                "INSERT OR REPLACE INTO holidays(date,name) VALUES(?,?)",
                (hd.isoformat(), hname),
            )
            audit("holiday.add", {"date": hd.isoformat(), "name": hname})
            st.success("Holiday added.")
        st.markdown("**All Holidays**")
        st.dataframe(
            df_read("SELECT * FROM holidays ORDER BY date"), width="stretch"
        )


def tab_data():
    st.subheader("📚 Data & Export")
    with st.expander("Bookings (filter by date)", expanded=True):
        d = st.date_input("Date", value=date.today(), key="data_date")
        b = df_read(
            """
            SELECT b.*, p.name as patient_name, p.phone, t.name as therapy_name, r.name as room_name
            FROM bookings b
            LEFT JOIN patients p ON p.id=b.patient_id
            LEFT JOIN therapies t ON t.id=b.therapy_id
            LEFT JOIN rooms r ON r.id=b.room_id
            WHERE b.date=? ORDER BY b.start_time
        """,
            (d.isoformat(),),
        )
        st.dataframe(b, width="stretch")
        export_csv_button(
            df_read("SELECT * FROM bookings"),
            "bookings.csv",
            "Download ALL bookings.csv",
        )

    with st.expander("Patients"):
        st.dataframe(
            df_read("SELECT * FROM patients ORDER BY name"), width="stretch"
        )
        export_csv_button(
            df_read("SELECT * FROM patients"), "patients.csv", "Download patients.csv"
        )

    with st.expander("Audit Log"):
        st.dataframe(
            df_read("SELECT * FROM audit ORDER BY ts DESC LIMIT 500"),
            width="stretch",
        )


# ---------- Export: schedule CSV for a date or range ----------
def export_schedule(start_date: date, end_date: date):
    df = df_read(
        """
        SELECT b.date, b.start_time, b.end_time,
               p.name  AS patient,
               t.name  AS therapy,
               r.name  AS room,
               b.therapist_ids
        FROM bookings b
        LEFT JOIN patients  p ON b.patient_id = p.id
        LEFT JOIN therapies t ON b.therapy_id = t.id
        LEFT JOIN rooms     r ON b.room_id = r.id
        WHERE date BETWEEN ? AND ?
        ORDER BY date, start_time
        """,
        (start_date.isoformat(), end_date.isoformat()),
    )
    if df.empty:
        st.warning("No bookings found for the selected date(s).")
        return
    fname = f"schedule_{start_date}_to_{end_date}.csv"
    st.download_button(
        label=f"📥 Download Schedule ({start_date} – {end_date})",
        data=df.to_csv(index=False).encode("utf-8"),
        file_name=fname,
        mime="text/csv",
        key="dl_schedule",
    )


def tab_export_schedule():
    st.subheader("🗓️ Export Daily / Range Schedule")
    c1, c2 = st.columns(2)
    with c1:
        start = st.date_input("Start Date", value=date.today(), key="sched_start")
    with c2:
        end = st.date_input("End Date", value=date.today(), key="sched_end")
    if st.button("Generate Schedule CSV", type="primary", key="btn_gen_schedule"):
        export_schedule(start, end)


def tab_settings():
    st.subheader("⚙️ Settings")
    s = get_settings()
    slot = st.number_input(
        "Slot minutes",
        min_value=5,
        max_value=60,
        step=5,
        value=int(s.get("slot_minutes", DEFAULT_SLOT_MIN)),
        key="set_slot",
    )
    day_start = st.text_input(
        "Clinic day start (HH:MM)",
        value=s.get("day_start", DEFAULT_DAY_START),
        key="set_start",
    )
    day_end = st.text_input(
        "Clinic day end (HH:MM)", value=s.get("day_end", DEFAULT_DAY_END), key="set_end"
    )
    turnover = st.number_input(
        "Turnover / Cleaning minutes after each session",
        min_value=0,
        max_value=120,
        value=int(s.get("turnover_minutes", 15)),
        key="set_turnover",
    )
    if st.button("Save Settings", type="primary", key="btn_save_settings"):
        set_setting("slot_minutes", slot)
        set_setting("day_start", day_start)
        set_setting("day_end", day_end)
        set_setting("turnover_minutes", turnover)
        audit(
            "settings.save",
            {
                "slot": slot,
                "day_start": day_start,
                "day_end": day_end,
                "turnover": turnover,
            },
        )
        st.success("Settings saved.")


# -----------------------------
# 🤖 Agent Mode (Natural Language Booking)
# -----------------------------


def _therapies_list():
    df = df_read("SELECT name FROM therapies ORDER BY name")
    return df["name"].tolist() if not df.empty else []


def _guess_therapy_from_text(text):
    names = _therapies_list()
    low = text.lower()
    for n in names:
        if n.lower() in low:
            return n, []
    # simple suggestions by first letter overlap
    sugg = []
    for n in names:
        if n and n[0].lower() in low:
            sugg.append(n)
    return None, sugg[:3]


def parse_agent_command(text: str):
    """Parse natural language into booking fields.
    Handles today/tomorrow/next Monday and explicit date formats, with a 5y sanity guard.
    """
    data = {
        "patient_name": None,
        "patient_phone": "",
        "patient_gender": "unspecified",
        "therapy_name": None,
        "date": None,
        "start_time": None,
        "notes": "",
    }
    t = text.strip()
    low = t.lower()

    # name
    if "," in t:
        data["patient_name"] = t.split(",", 1)[0].strip()
    else:
        m = re.search(
            r"^([A-Za-z\s.'-]{3,})\s+(?:wants|want|would|needs|would like)\b", t, re.I
        )
        if m:
            data["patient_name"] = m.group(1).strip()

    # gender
    if re.search(r"\bmale\b", low):
        data["patient_gender"] = "male"
    elif re.search(r"\bfemale\b", low):
        data["patient_gender"] = "female"

    # therapy
    therapy, suggestions = _guess_therapy_from_text(t)
    if therapy:
        data["therapy_name"] = therapy

    # ---------- DATE ----------
    today = date.today()

    # relative words
    if re.search(r"\bday after tomorrow\b", low):
        data["date"] = today + timedelta(days=2)
    elif re.search(r"\btomorrow\b", low):
        data["date"] = today + timedelta(days=1)
    elif re.search(r"\btoday\b", low):
        data["date"] = today

    # next weekday
    if data["date"] is None:
        dow_map = {
            "monday": 0,
            "tuesday": 1,
            "wednesday": 2,
            "thursday": 3,
            "friday": 4,
            "saturday": 5,
            "sunday": 6,
        }
        m = re.search(
            r"\bnext\s+(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
            low,
        )
        if m:
            target = dow_map[m.group(1)]
            delta = (target - today.weekday() + 7) % 7
            delta = 7 if delta == 0 else delta
            data["date"] = today + timedelta(days=delta)

    # explicit dd-mm-(yy)yy or dd/mm/(yy)yy
    if data["date"] is None:
        m = re.search(r"\b(\d{1,2})[-/\.](\d{1,2})[-/\.](\d{2,4})\b", t)
        if m:
            d1, m1, y1 = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if y1 < 100:
                y1 += 2000
            try:
                data["date"] = date(y1, m1, d1)
            except Exception:
                pass

    # explicit yyyy-mm-dd
    if data["date"] is None:
        m = re.search(r"\b(\d{4})[-/\.](\d{1,2})[-/\.](\d{1,2})\b", t)
        if m:
            y1, m1, d1 = int(m.group(1)), int(m.group(2)), int(m.group(3))
            try:
                data["date"] = date(y1, m1, d1)
            except Exception:
                pass

    # month name: "27 Oct 2025" or "on 27 October"
    if data["date"] is None:
        m = re.search(r"\b(?:on\s+)?(\d{1,2})\s+([A-Za-z]{3,})\s*(\d{2,4})?\b", t)
        if m:
            day_i = int(m.group(1))
            mon_s = m.group(2)[:3].lower()
            y_i = int(m.group(3)) if m.group(3) else today.year
            if y_i < 100:
                y_i += 2000
            mon_map = {
                "jan": 1,
                "feb": 2,
                "mar": 3,
                "apr": 4,
                "may": 5,
                "jun": 6,
                "jul": 7,
                "aug": 8,
                "sep": 9,
                "oct": 10,
                "nov": 11,
                "dec": 12,
            }
            if mon_s in mon_map:
                try:
                    data["date"] = date(y_i, mon_map[mon_s], day_i)
                except Exception:
                    pass

    # guard: if parsed far future (> +5y), drop it
    if data["date"] is not None and data["date"] > today + timedelta(days=365 * 5):
        data["date"] = None

    # ---------- TIME ----------
    tm = re.search(r"\bat\s+([0-9:apm\s\.]+)\b", low, re.I)
    if tm:
        try:
            data["start_time"] = parse_time_str(tm.group(1))
        except Exception:
            pass
    if data["start_time"] is None:
        tm2 = re.search(
            r"(\b\d{1,2}[:\.]?\d{0,2}\s*(?:am|pm)\b|\b\d{1,2}:\d{2}\b)", low, re.I
        )
        if tm2:
            try:
                data["start_time"] = parse_time_str(tm2.group(1))
            except Exception:
                pass

    missing = [
        k
        for k in ["patient_name", "therapy_name", "date", "start_time"]
        if not data.get(k)
    ]
    return data, missing, suggestions


def tab_agent():
    st.subheader("🤖 Agent Booking (type natural language)")
    st.caption("Example: *Suresh, 40 y, male wants to book Abhyanga at 11am tomorrow*")
    if "agent_state" not in st.session_state:
        st.session_state.agent_state = {}

    text = st.text_area("Type the booking request", key="agent_input", height=90)
    col = st.columns([1, 1, 1])
    with col[0]:
        parse_btn = st.button("Parse", key="agent_parse")
    with col[1]:
        clear_btn = st.button("Clear", key="agent_clear")
    if clear_btn:
        st.session_state.agent_state = {}
        st.experimental_rerun()

    if parse_btn and text.strip():
        data, missing, suggestions = parse_agent_command(text)
        st.session_state.agent_state = {
            "data": data,
            "missing": missing,
            "suggestions": suggestions,
        }

    if "data" in st.session_state.agent_state:
        data = st.session_state.agent_state["data"]
        missing = st.session_state.agent_state["missing"]
        suggestions = st.session_state.agent_state.get("suggestions", [])

        st.markdown("### Parsed")
        c1, c2, c3 = st.columns(3)
        with c1:
            data["patient_name"] = st.text_input(
                "Patient Name", value=data.get("patient_name") or "", key="ag_name"
            )
            data["patient_phone"] = st.text_input(
                "Phone (optional)",
                value=data.get("patient_phone") or "",
                key="ag_phone",
            )
        with c2:
            data["patient_gender"] = st.selectbox(
                "Gender",
                ["unspecified", "male", "female"],
                index=["unspecified", "male", "female"].index(
                    data.get("patient_gender", "unspecified")
                ),
                key="ag_gender",
            )
            th_names = df_read("SELECT name FROM therapies ORDER BY name")[
                "name"
            ].tolist()
            default = (
                data.get("therapy_name")
                if data.get("therapy_name") in th_names
                else (
                    suggestions[0] if suggestions else (th_names[0] if th_names else "")
                )
            )
            data["therapy_name"] = st.selectbox(
                "Therapy",
                th_names,
                index=(
                    (th_names.index(default) if default in th_names else 0)
                    if th_names
                    else 0
                ),
                key="ag_therapy",
            )
        with c3:
            d_default = data.get("date") or date.today()
            t_default = data.get("start_time") or parse_time_str(
                get_settings().get("day_start", "08:30")
            )
            data["date"] = st.date_input("Date", value=d_default, key="ag_date")
            data["start_time"] = st.time_input(
                "Start Time", value=t_default, key="ag_time"
            )

        data["notes"] = st.text_input(
            "Notes (optional)", value=data.get("notes") or "", key="ag_notes"
        )

        need = [
            k
            for k in ["patient_name", "therapy_name", "date", "start_time"]
            if not data.get(k)
        ]
        if need:
            st.warning("I still need: " + ", ".join(need))
        else:
            if st.button("Confirm & Book", type="primary", key="ag_book"):
                bid, err = create_booking(data)
                if err:
                    st.error(err)
                else:
                    st.success(
                        f"Booked {data['therapy_name']} for {data['patient_name']} on {data['date']} at {timestr(data['start_time'])}. Booking ID: {bid}"
                    )


# -----------------------------
# Main App
# -----------------------------


def main():
    st.set_page_config(page_title=APP_TITLE, page_icon="🗓️", layout="wide")
    init_db()
    sidebar_master()

    st.title(APP_TITLE)
    tabs = st.tabs(
        [
            "➕ New Booking",
            "📅 Day Calendar",
            "🤖 Agent",
            "👥 Therapists",
            "🚪 Rooms",
            "🧴 Therapies",
            "🧰 Equipment",
            "🗓️ Leaves & Holidays",
            "📚 Data",
            "🗓️ Export Schedule",
            "⚙️ Settings",
        ]
    )
    with tabs[0]:
        tab_new_booking()
    with tabs[1]:
        tab_calendar()
    with tabs[2]:
        tab_agent()
    with tabs[3]:
        tab_therapists()
    with tabs[4]:
        tab_rooms()
    with tabs[5]:
        tab_therapies()
    with tabs[6]:
        tab_equipment()
    with tabs[7]:
        tab_leaves_holidays()
    with tabs[8]:
        tab_data()
    with tabs[9]:
        tab_export_schedule()
    with tabs[10]:
        tab_settings()


if __name__ == "__main__":
    main()
