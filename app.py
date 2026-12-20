import streamlit as st
import sqlite3
from datetime import datetime, date, time, timedelta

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

def get_booking_by_id(booking_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
    conn.close()
    return dict(row) if row else None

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

STATUS_OPTIONS = ["已預約", "出租中", "維修中"]
STATUS_COLORS = {
    "已預約": "#3b82f6",   # 藍
    "出租中": "#10b981",   # 綠
    "維修中": "#ef4444",   # 紅
}

# -------------------- 彈出視窗：新增排車 --------------------
@st.dialog("➕ 新增排車 / 預約")
def open_add_booking_dialog(all_vehicles, default_start_date):
    with st.form("add_booking_form", clear_on_submit=True):
        plate_options = [v["plate"] for v in all_vehicles]
        f_plate = st.selectbox("選擇車號", plate_options)
        f_status = st.selectbox("狀態", STATUS_OPTIONS)

        c1, c2 = st.columns(2)
        with c1:
            f_start_date = st.date_input("取車日期", value=default_start_date)
            f_start_time = st.time_input("取車時間", value=time(9, 0))
        with c2:
            f_end_date = st.date_input("還車日期", value=default_start_date)
            f_end_time = st.time_input("還車時間", value=time(18, 0))

        f_loc = st.text_input("地點代碼/短標籤（如 K港、T港、KLOOK、長租）")
        f_name = st.text_input("客戶姓名")
        f_phone = st.text_input("聯絡電話")
        f_notes = st.text_area("備註")

        submitted = st.form_submit_button("儲存排車單", use_container_width=True, type="primary")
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

# -------------------- 單筆訂單編輯 / 刪除表單元件 --------------------
def render_booking_editor(b, all_vehicles, key_prefix="edit"):
    plate_options = [v["plate"] for v in all_vehicles]
    with st.form(f"{key_prefix}_form_{b['id']}"):
        ec1, ec2 = st.columns(2)
        s_dt_obj = datetime.strptime(b["start_datetime"], "%Y-%m-%d %H:%M")
        e_dt_obj = datetime.strptime(b["end_datetime"], "%Y-%m-%d %H:%M")

        with ec1:
            e_plate = st.selectbox(
                "車號",
                plate_options,
                index=plate_options.index(b["vehicle_plate"]) if b["vehicle_plate"] in plate_options else 0,
                key=f"{key_prefix}_ep_{b['id']}",
            )
            e_status = st.selectbox(
                "狀態",
                STATUS_OPTIONS,
                index=STATUS_OPTIONS.index(b["status"]) if b["status"] in STATUS_OPTIONS else 0,
                key=f"{key_prefix}_es_{b['id']}",
            )
            e_start_date = st.date_input("取車日期", value=s_dt_obj.date(), key=f"{key_prefix}_esd_{b['id']}")
            e_start_time = st.time_input("取車時間", value=s_dt_obj.time(), key=f"{key_prefix}_est_{b['id']}")
        with ec2:
            e_loc = st.text_input("地點代碼/短標籤", value=b["location_code"] or "", key=f"{key_prefix}_el_{b['id']}")
            e_name = st.text_input("客戶姓名", value=b["customer_name"] or "", key=f"{key_prefix}_en_{b['id']}")
            e_end_date = st.date_input("還車日期", value=e_dt_obj.date(), key=f"{key_prefix}_eed_{b['id']}")
            e_end_time = st.time_input("還車時間", value=e_dt_obj.time(), key=f"{key_prefix}_eet_{b['id']}")

        e_phone = st.text_input("聯絡電話", value=b["phone"] or "", key=f"{key_prefix}_eph_{b['id']}")
        e_notes = st.text_area("備註", value=b["notes"] or "", key=f"{key_prefix}_eno_{b['id']}")

        btn_col1, btn_col2 = st.columns([1, 1])
        with btn_col1:
            save_clicked = st.form_submit_button("💾 儲存修改", use_container_width=True)
        with btn_col2:
            del_clicked = st.form_submit_button("🗑️ 刪除此筆訂單", use_container_width=True)

        if save_clicked:
            new_start = f"{e_start_date.isoformat()} {e_start_time.strftime('%H:%M')}"
            new_end = f"{e_end_date.isoformat()} {e_end_time.strftime('%H:%M')}"
            if new_end <= new_start:
                st.error("還車時間必須晚於取車時間！")
            else:
                ok, msg = update_booking(b["id"], e_plate, new_start, new_end, e_status, e_name, e_phone, e_loc, e_notes)
                if ok:
                    st.success(msg)
                    st.rerun()
                else:
                    st.error(msg)
        if del_clicked:
            delete_booking(b["id"])
            if "booking_id" in st.query_params:
                del st.query_params["booking_id"]
            st.success("已刪除！")
            st.rerun()

# -------------------- 介面標題與右側加號按鈕 --------------------
all_vehicles = get_vehicles()
today = date.today()

title_col, add_btn_col = st.columns([5, 1])
with title_col:
    st.title("🚗 租車系統 - 30天矩陣排車單")
with add_btn_col:
    st.write("")
    st.write("")
    add_clicked = st.button("➕ 新增排車", use_container_width=True, type="primary")

NUM_DAYS = 30
col_date, col_range, col_filter = st.columns([1.2, 1.5, 2])
with col_date:
    start_date = st.date_input("開始日期（往後顯示 30 天）", value=today)
with col_range:
    end_date = start_date + timedelta(days=NUM_DAYS - 1)
    st.write("")
    st.write("")
    st.caption(f"📅 顯示區間：**{start_date.strftime('%Y/%m/%d')}** ～ **{end_date.strftime('%Y/%m/%d')}**")

models = ["全部車款"] + sorted(list(set(v["model"] for v in all_vehicles)))
with col_filter:
    selected_model = st.selectbox("篩選車款", models)

if add_clicked:
    open_add_booking_dialog(all_vehicles, start_date)

vehicles = all_vehicles if selected_model == "全部車款" else [v for v in all_vehicles if v["model"] == selected_model]
bookings = get_bookings()

# -------------------- 分頁切換：排車單 vs 訂單明細 --------------------
tab_schedule, tab_list = st.tabs(["📅 30天排車單", "📋 區間訂單明細"])

weekday_map = ["一", "二", "三", "四", "五", "六", "日"]
date_list = [start_date + timedelta(days=i) for i in range(NUM_DAYS)]
window_start_dt = datetime.combine(start_date, time(0, 0))
window_end_dt = datetime.combine(end_date, time(23, 59))
total_window_minutes = NUM_DAYS * 24 * 60

with tab_schedule:
    st.markdown(
        """
        <div style="margin-bottom:8px; font-size:14px;">
            <span style="display:inline-block;width:12px;height:12px;background:#3b82f6;border-radius:2px;margin-right:4px;"></span>已預約
            &nbsp;&nbsp;
            <span style="display:inline-block;width:12px;height:12px;background:#10b981;border-radius:2px;margin-right:4px;"></span>出租中
            &nbsp;&nbsp;
            <span style="display:inline-block;width:12px;height:12px;background:#ef4444;border-radius:2px;margin-right:4px;"></span>維修中
            &nbsp;&nbsp;
            <span style="color:#64748b; font-size:12px;">（💡 點擊任一條訂單長條即可在下方查看 / 編輯該筆訂單）</span>
        </div>
        """,
        unsafe_allow_html=True,
    )

    html = """
    <style>
    .dispatch-table {
        width: 100%;
        border-collapse: collapse;
        font-size: 12px;
        text-align: center;
        background-color: #ffffff;
        color: #111827;
        table-layout: fixed;
    }
    .dispatch-table th, .dispatch-table td {
        border: 1px solid #cbd5e1;
        padding: 0;
        height: 38px;
        vertical-align: middle;
    }
    .dispatch-table th.weekend {
        background-color: #fee2e2;
        color: #b91c1c;
    }
    .dispatch-table td.model-col {
        font-weight: bold;
        background-color: #f8fafc;
        width: 90px;
    }
    .dispatch-table td.plate-col {
        font-weight: 600;
        background-color: #f1f5f9;
        width: 90px;
    }
    .timeline-cell {
        position: relative;
        padding: 0 !important;
        height: 40px;
    }
    .timeline-bg {
        display: flex;
        width: 100%;
        height: 100%;
    }
    .timeline-day-bg {
        flex: 1;
        border-right: 1px solid #e2e8f0;
        height: 100%;
        box-sizing: border-box;
    }
    .timeline-day-bg:last-child {
        border-right: none;
    }
    .timeline-day-bg.weekend-bg {
        background-color: #fff1f2;
    }
    a.booking-bar {
        position: absolute;
        top: 5px;
        height: 30px;
        color: #ffffff !important;
        text-decoration: none !important;
        border-radius: 4px;
        display: flex;
        align-items: center;
        justify-content: space-between;
        padding: 0 5px;
        font-size: 11px;
        font-weight: 600;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
        box-sizing: border-box;
        border: 1px solid rgba(255, 255, 255, 0.75);
        z-index: 2;
        cursor: pointer;
        transition: filter 0.15s ease, transform 0.15s ease;
    }
    a.booking-bar:hover {
        filter: brightness(1.1);
        z-index: 5;
        box-shadow: 0 2px 6px rgba(0, 0, 0, 0.25);
    }
    .bar-time {
        font-size: 10px;
        font-weight: 400;
        opacity: 0.92;
    }
    .bar-label {
        margin: 0 auto;
        padding: 0 3px;
    }
    </style>
    <div style="overflow-x:auto;">
    <table class="dispatch-table">
    <thead>
    <tr>
        <th rowspan="2" style="width:90px;">車款</th>
        <th rowspan="2" style="width:90px;">車號</th>
    """

    for d_obj in date_list:
        wd = d_obj.weekday()
        cls = "weekend" if wd >= 5 else ""
        html += f'<th class="{cls}">{weekday_map[wd]}</th>'
    html += "</tr><tr>"
    for idx, d_obj in enumerate(date_list):
        wd = d_obj.weekday()
        cls = "weekend" if wd >= 5 else ""
        label_d = f"{d_obj.month}/{d_obj.day}" if (idx == 0 or d_obj.day == 1) else f"{d_obj.day}"
        html += f'<th class="{cls}" style="font-size:11px;">{label_d}</th>'
    html += "</tr></thead><tbody>"

    grouped_vehicles = {}
    for v in vehicles:
        grouped_vehicles.setdefault(v["model"], []).append(v)

    bg_cells_html = '<div class="timeline-bg">'
    for d_obj in date_list:
        wd = d_obj.weekday()
        cls = "timeline-day-bg weekend-bg" if wd >= 5 else "timeline-day-bg"
        bg_cells_html += f'<div class="{cls}"></div>'
    bg_cells_html += '</div>'

    for model_name, v_list in grouped_vehicles.items():
        rowspan = len(v_list)
        for idx, v in enumerate(v_list):
            plate = v["plate"]
            html += "<tr>"
            if idx == 0:
                html += f'<td class="model-col" rowspan="{rowspan}">{model_name}</td>'
            html += f'<td class="plate-col">{plate}</td>'

            v_bookings = []
            for b in bookings:
                if b["vehicle_plate"] != plate:
                    continue
                s_dt = datetime.strptime(b["start_datetime"], "%Y-%m-%d %H:%M")
                e_dt = datetime.strptime(b["end_datetime"], "%Y-%m-%d %H:%M")
                if e_dt > window_start_dt and s_dt < window_end_dt:
                    v_bookings.append((s_dt, e_dt, b))

            bars_html = ""
            for s_dt, e_dt, b in v_bookings:
                clamped_start = max(s_dt, window_start_dt)
                clamped_end = min(e_dt, window_end_dt)

                start_min = (clamped_start - window_start_dt).total_seconds() / 60.0
                end_min = (clamped_end - window_start_dt).total_seconds() / 60.0

                left_pct = (start_min / total_window_minutes) * 100.0
                width_pct = max(((end_min - start_min) / total_window_minutes) * 100.0, 0.8)

                color = STATUS_COLORS.get(b["status"], "#64748b")
                label = b["location_code"] or b["status"]
                start_time_str = b["start_datetime"][11:16] if s_dt >= window_start_dt else ""
                end_time_str = b["end_datetime"][11:16] if e_dt <= window_end_dt else ""
                tooltip = f"{b['status']}｜{b['customer_name'] or '-'}｜{b['start_datetime']} ~ {b['end_datetime']}｜點我查看詳情"

                bars_html += (
                    f'<a href="?booking_id={b["id"]}" target="_self" class="booking-bar" '
                    f'style="left:{left_pct:.3f}%; width:{width_pct:.3f}%; background:{color};" title="{tooltip}">'
                    f'<span class="bar-time">{start_time_str}</span>'
                    f'<span class="bar-label">{label}</span>'
                    f'<span class="bar-time">{end_time_str}</span>'
                    f'</a>'
                )

            html += f'<td class="timeline-cell" colspan="{NUM_DAYS}">{bg_cells_html}{bars_html}</td>'
            html += "</tr>"

    html += "</tbody></table></div>"
    st.markdown(html, unsafe_allow_html=True)

    # ---------- 點擊長條後顯示該筆訂單詳情 ----------
    selected_id_str = st.query_params.get("booking_id")
    if selected_id_str:
        try:
            selected_b = get_booking_by_id(int(selected_id_str))
        except ValueError:
            selected_b = None

        if selected_b:
            st.divider()
            h_col1, h_col2 = st.columns([4, 1])
            with h_col1:
                st.subheader(
                    f"🔎 已選取訂單：【{selected_b['status']}】{selected_b['vehicle_plate']} ｜ {selected_b['start_datetime']} ~ {selected_b['end_datetime']}"
                )
            with h_col2:
                if st.button("✖️ 關閉詳情", use_container_width=True):
                    del st.query_params["booking_id"]
                    st.rerun()

            render_booking_editor(selected_b, all_vehicles, key_prefix="clicked")

with tab_list:
    st.subheader(f"📋 區間訂單明細（{start_date.strftime('%Y/%m/%d')} ～ {end_date.strftime('%Y/%m/%d')}）")

    window_bookings = []
    for b in bookings:
        s_dt = datetime.strptime(b["start_datetime"], "%Y-%m-%d %H:%M")
        e_dt = datetime.strptime(b["end_datetime"], "%Y-%m-%d %H:%M")
        if (e_dt > window_start_dt and s_dt < window_end_dt) and (
            selected_model == "全部車款" or any(v["plate"] == b["vehicle_plate"] for v in vehicles)
        ):
            window_bookings.append(b)

    if not window_bookings:
        st.info("這個 30 天區間內目前還沒有排車紀錄，可以點右上角的「➕ 新增排車」加入第一筆！")
    else:
        for b in window_bookings:
            with st.expander(
                f"【{b['status']}】{b['vehicle_plate']} ｜ {b['start_datetime']} ~ {b['end_datetime']} ｜ {b['location_code'] or '無標籤'}"
            ):
                render_booking_editor(b, all_vehicles, key_prefix="tab")
