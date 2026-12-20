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
    # 撞期檢查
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

vehicles = get_vehicles()
models = ["全部車款"] + sorted(list(set(v["model"] for v in vehicles)))
with col_filter:
    selected_model = st.selectbox("篩選車款", models)

if selected_model != "全部車款":
    vehicles = [v for v in vehicles if v["model"] == selected_model]

bookings = get_bookings()

# 狀態顏色對照表
STATUS_COLORS = {
    "已預約": "#3b82f6",   # 藍
    "出租中": "#10b981",   # 綠
    "維修中": "#ef4444",   # 紅
}

# -------------------- 側邊欄：新增排車 --------------------
with st.sidebar:
    st.header("➕ 新增排車 / 預約")
    with st.form("add_booking_form", clear_on_submit=True):
        plate_options = [v["plate"] for v in get_vehicles()]
        f_plate = st.selectbox("選擇車號", plate_options)
        f_status = st.selectbox("狀態", ["已預約", "出租中", "維修中"])
        
        c1, c2 = st.columns(2)
        with c1:
            f_start_date = st.date_input("取車日期", value=date(selected_year, selected_month, 1))
            f_start_time = st.time_input("取車時間", value=time(9, 0))
        with c2:
            f_end_date = st.date_input("還車日期", value=date(selected_year, selected_month, 1))
            f_end_time = st.time_input("還車時間", value=time(18, 0))

        f_loc = st.text_input("地點代碼/短標籤（如 K港、T港、長租）")
        f_name = st.text_input("客戶姓名")
        f_phone = st.text_input("聯絡電話")
        f_notes = st.text_area("備註")

        submitted = st.form_submit_button("儲存排車單", use_container_width=True)
        if submitted:
            start_dt_str = f"{f_start_date.isoformat()} {f_start_time.strftime('%H:%M')}"
            end_dt_str = f"{f_end_date.isoformat()} {f_end_time.strftime('%H:%M')}"
            if end_dt_str <= start_dt_str:
                st.error("還車時間必須晚於取車時間！")
            else:
                ok, msg = add_booking(f_plate, start_dt_str, end_dt_str, f_status, f_name, f_phone, f_loc, f_notes)
                if ok:
                    st.success(msg)
                    st.rerun()
                else:
                    st.error(msg)

# -------------------- 繪製整月矩陣排車表 --------------------
st.markdown(
    """
    <div style="margin-bottom:8px; font-size:14px;">
        <span style="display:inline-block;width:12px;height:12px;background:#3b82f6;border-radius:2px;margin-right:4px;"></span>已預約
        &nbsp;&nbsp;
        <span style="display:inline-block;width:12px;height:12px;background:#10b981;border-radius:2px;margin-right:4px;"></span>出租中
        &nbsp;&nbsp;
        <span style="display:inline-block;width:12px;height:12px;background:#ef4444;border-radius:2px;margin-right:4px;"></span>維修中
    </div>
    """,
    unsafe_allow_html=True,
)

num_days = calendar.monthrange(selected_year, selected_month)[1]
weekday_map = ["一", "二", "三", "四", "五", "六", "日"]

# HTML 表格樣式
html = """
<style>
.dispatch-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 12px;
    text-align: center;
    background-color: #ffffff;
    color: #111827;
}
.dispatch-table th, .dispatch-table td {
    border: 1px solid #cbd5e1;
    padding: 4px 2px;
    min-width: 28px;
    height: 36px;
}
.dispatch-table th.weekend {
    background-color: #fee2e2;
    color: #b91c1c;
}
.dispatch-table td.model-col {
    font-weight: bold;
    background-color: #f8fafc;
    min-width: 85px;
}
.dispatch-table td.plate-col {
    font-weight: 600;
    background-color: #f1f5f9;
    min-width: 85px;
}
.booking-chip {
    color: white;
    border-radius: 3px;
    padding: 2px 1px;
    font-size: 10px;
    line-height: 1.2;
    display: block;
    margin: 1px 0;
}
</style>
<div style="overflow-x:auto;">
<table class="dispatch-table">
<thead>
<tr>
    <th rowspan="2">車款</th>
    <th rowspan="2">車號</th>
"""

for d in range(1, num_days + 1):
    wd = date(selected_year, selected_month, d).weekday()
    cls = "weekend" if wd >= 5 else ""
    html += f'<th class="{cls}">{weekday_map[wd]}</th>'
html += "</tr><tr>"
for d in range(1, num_days + 1):
    wd = date(selected_year, selected_month, d).weekday()
    cls = "weekend" if wd >= 5 else ""
    html += f'<th class="{cls}">{d}</th>'
html += "</tr></thead><tbody>"

for v in vehicles:
    plate = v["plate"]
    html += f'<tr><td class="model-col">{v["model"]}</td><td class="plate-col">{plate}</td>'
    v_bookings = [b for b in bookings if b["vehicle_plate"] == plate]

    for d in range(1, num_days + 1):
        day_start = f"{selected_year:04d}-{selected_month:02d}-{d:02d} 00:00"
        day_end = f"{selected_year:04d}-{selected_month:02d}-{d:02d} 23:59"
        day_hits = [
            b for b in v_bookings
            if not (b["end_datetime"] < day_start or b["start_datetime"] > day_end)
        ]
        cell_content = ""
        for b in day_hits:
            color = STATUS_COLORS.get(b["status"], "#64748b")
            label = b["location_code"] or b["status"]
            # 若當天是起租或還車日，顯示時間
            time_tag = ""
            if b["start_datetime"].startswith(f"{selected_year:04d}-{selected_month:02d}-{d:02d}"):
                time_tag = b["start_datetime"][11:16]
            elif b["end_datetime"].startswith(f"{selected_year:04d}-{selected_month:02d}-{d:02d}"):
                time_tag = b["end_datetime"][11:16]
            text = f"{label}<br>{time_tag}" if time_tag else label
            cell_content += f'<span class="booking-chip" style="background:{color};" title="{b["status"]}｜{b["customer_name"]}｜{b["start_datetime"]} ~ {b["end_datetime"]}">{text}</span>'
        html += f"<td>{cell_content}</td>"
    html += "</tr>"

html += "</tbody></table></div>"
st.markdown(html, unsafe_allow_html=True)

# -------------------- 訂單明細查看與刪除 --------------------
st.divider()
st.subheader("📋 當月訂單明細（查看 / 刪除）")

month_prefix = f"{selected_year:04d}-{selected_month:02d}"
month_bookings = [
    b for b in bookings
    if (b["start_datetime"].startswith(month_prefix) or b["end_datetime"].startswith(month_prefix))
    and (selected_model == "全部車款" or any(v["plate"] == b["vehicle_plate"] for v in vehicles))
]

if not month_bookings:
    st.info("這個月份目前還沒有排車紀錄，可以從左側邊欄新增第一筆！")
else:
    for b in month_bookings:
        with st.expander(f"【{b['status']}】{b['vehicle_plate']} ｜ {b['start_datetime']} ~ {b['end_datetime']} ｜ {b['location_code'] or '無標籤'}"):
            st.write(f"**客戶姓名：** {b['customer_name'] or '-'}")
            st.write(f"**聯絡電話：** {b['phone'] or '-'}")
            st.write(f"**備註：** {b['notes'] or '-'}")
            if st.button("🗑️ 刪除此筆訂單", key=f"del_{b['id']}"):
                delete_booking(b["id"])
                st.success("已刪除！")
                st.rerun()