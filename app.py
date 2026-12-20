import streamlit as st
import sqlite3
import calendar
from datetime import datetime, date, time

st.set_page_config(page_title="租車排車單系統", layout="wide")

DB_PATH = "database.db"

# -------------------- 資料庫初始化 --------------------
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS vehicles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            model TEXT NOT NULL,
            plate TEXT UNIQUE NOT NULL
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vehicle_plate TEXT NOT NULL,
            start_datetime TEXT NOT NULL,
            end_datetime TEXT NOT NULL,
            status TEXT NOT NULL,
            customer_name TEXT,
            phone TEXT,
            location_code TEXT,
            notes TEXT,
            FOREIGN KEY (vehicle_plate) REFERENCES vehicles(plate)
        )
    """)
    default_vehicles = [
        ("STARIA九座", "RAP-3871"),
        ("STARIA九座", "RAP-3851"),
        ("VIOS", "RFT-0563"),
        ("VIOS", "RDM-0220"),
        ("VIOS", "RDM-0221"),
    ]
    cursor.executemany(
        "INSERT OR IGNORE INTO vehicles (model, plate) VALUES (?, ?)",
        default_vehicles,
    )
    conn.commit()
    conn.close()

def get_vehicles():
    conn = get_db()
    rows = conn.execute("SELECT * FROM vehicles ORDER BY model, plate").fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_bookings():
    conn = get_db()
    rows = conn.execute("SELECT * FROM bookings ORDER BY start_datetime").fetchall()
    conn.close()
    return [dict(r) for r in rows]

def add_booking(plate, start_dt, end_dt, status, name, phone, loc, notes):
    conn = get_db()
    conflict = conn.execute("""
        SELECT * FROM bookings
        WHERE vehicle_plate = ?
          AND NOT (end_datetime <= ? OR start_datetime >= ?)
    """, (plate, start_dt, end_dt)).fetchone()
    if conflict:
        conn.close()
        return False, "該時段已有排車紀錄，請確認是否撞期！"

    conn.execute("""
        INSERT INTO bookings (vehicle_plate, start_datetime, end_datetime, status, customer_name, phone, location_code, notes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (plate, start_dt, end_dt, status, name, phone, loc, notes))
    conn.commit()
    conn.close()
    return True, "新增成功！"

def update_booking(booking_id, plate, start_dt, end_dt, status, name, phone, loc, notes):
    conn = get_db()
    conflict = conn.execute("""
        SELECT * FROM bookings
        WHERE vehicle_plate = ?
          AND id != ?
          AND NOT (end_datetime <= ? OR start_datetime >= ?)
    """, (plate, booking_id, start_dt, end_dt)).fetchone()
    if conflict:
        conn.close()
        return False, "更新失敗：該時段與其他訂單撞期！"

    conn.execute("""
        UPDATE bookings
        SET vehicle_plate = ?, start_datetime = ?, end_datetime = ?, status = ?,
            customer_name = ?, phone = ?, location_code = ?, notes = ?
        WHERE id = ?
    """, (plate, start_dt, end_dt, status, name, phone, loc, notes, booking_id))
    conn.commit()
    conn.close()
    return True, "已更新訂單！"

def delete_booking(booking_id):
    conn = get_db()
    conn.execute("DELETE FROM bookings WHERE id = ?", (booking_id,))
    conn.commit()
    conn.close()

init_db()

# -------------------- 介面標題與月份選擇 --------------------
st.title("🚗 租車系統 - 整月矩陣排車單")

col_y, col_m, col_filter = st.columns([1, 1, 2])
today = date.today()
with col_y:
    selected_year = st.number_input("年份", min_value=2024, max_value=2035, value=today.year)
with col_m:
    selected_month = st.selectbox("月份", list(range(1, 13)), index=today.month - 1)

all_vehicles = get_vehicles()
models = ["全部車款"] + sorted(list(set(v["model"] for v in all_vehicles)))
with col_filter:
    selected_model = st.selectbox("篩選車款", models)

vehicles = all_vehicles if selected_model == "全部車款" else [v for v in all_vehicles if v["model"] == selected_model]
bookings = get_bookings()

STATUS_OPTIONS = ["已預約", "出租中", "維修中"]
STATUS_COLORS = {
    "已預約": "#3b82f6",   # 藍
    "出租中": "#10b981",   # 綠
    "維修中": "#ef4444",   # 紅
}

# -------------------- 側邊欄：新增排車 --------------------
with st.sidebar:
    st.header("➕ 新增排車 / 預約")
    with st.form("add_booking_form", clear_on_submit=True):
        plate_options = [v["plate"] for v in all_vehicles]
        f_plate = st.selectbox("選擇車號", plate_options)
        f_status = st.selectbox("狀態", STATUS_OPTIONS)

        c1, c2 = st.columns(2)
        with c1:
            f_start_date = st.date_input("取車日期", value=date(selected_year, selected_month, 1))
            f_start_time = st.time_input("取車時間", value=time(9, 0))
        with c2:
            f_end_date = st.date_input("還車日期", value=date(selected_year, selected_month, 1))
            f_end_time = st.time_input("還車時間", value=time(18, 0))

        f_loc = st.text_input("地點代碼/短標籤（如 K港、T港、KLOOK、長租）")
        f_name = st.text_input("客戶姓名")
        f_phone = st.text_input("聯絡電話")
        f_notes = st.text_area("備註")

        submitted = st.form_submit_button("儲存排車單", use_container_
