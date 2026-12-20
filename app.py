import streamlit as st
import sqlite3
import requests
from datetime import datetime, date, time, timedelta

st.set_page_config(page_title="租車排車單系統", layout="wide")

# -------------------- Google Sheets API 設定 --------------------
GAS_URL = "https://script.google.com/macros/s/AKfycbyKTgLqL-0c2zaaRSGncwBzYttPWZRNCT4z-MAtHfwUXLazkUH3TqKvHtl1SzcFNaDeuw/exec"
DB_PATH = "database.db"

STATUS_OPTIONS = ["已預約", "出租中", "維修中"]
STATUS_COLORS = {
    "已預約": "#3b82f6",   # 藍
    "出租中": "#10b981",   # 綠
    "維修中": "#ef4444",   # 紅
}
VEHICLE_STATUS_OPTIONS = ["可排車", "長租中", "停用報廢"]
SEAT_OPTIONS = ["九座", "七座", "五座", "其他"]

# -------------------- 固定公司與統一編號清單 --------------------
COMPANY_MAP = {
    "未指定": "",
    "赫茲租賃有限公司": "23384513",
    "赫茲國際有限公司": "53900070",
    "赫日國際有限公司": "83786580",
    "尚鼎租賃有限公司": "50850836",
    "地然懺路有限公司": "50802877",
    "尚允租賃有限公司": "96847510",
    "尚御租賃有限公司": "96776000",
}
COMPANY_NAMES = list(COMPANY_MAP.keys())

def format_company_option(name):
    tax_id = COMPANY_MAP.get(name, "")
    return f"{name}（{tax_id}）" if tax_id else name

# -------------------- 台灣縣市與鄉鎮市區連動資料 --------------------
TAIWAN_DISTRICTS = {
    "未指定": ["未指定"],
    "臺北市": ["中正區", "大同區", "中山區", "松山區", "大安區", "萬華區", "信義區", "士林區", "北投區", "內湖區", "南港區", "文山區"],
    "新北市": ["板橋區", "三重區", "中和區", "永和區", "新莊區", "新店區", "樹林區", "鶯歌區", "三峽區", "淡水區", "汐止區", "瑞芳區", "土城區", "蘆洲區", "五股區", "泰山區", "林口區", "深坑區", "石碇區", "坪林區", "三芝區", "石門區", "八里區", "平溪區", "雙溪區", "貢寮區", "金山區", "萬里區", "烏來區"],
    "桃園市": ["桃園區", "中壢區", "平鎮區", "八德區", "楊梅區", "蘆竹區", "大溪區", "龍潭區", "龜山區", "大園區", "觀音區", "新屋區", "復興區"],
    "臺中市": ["中區", "東區", "南區", "西區", "北區", "北屯區", "西屯區", "南屯區", "太平區", "大里區", "霧峰區", "烏日區", "豐原區", "后里區", "石岡區", "東勢區", "和平區", "新社區", "潭子區", "大雅區", "神岡區", "大肚區", "沙鹿區", "龍井區", "梧棲區", "清水區", "大甲區", "外埔區", "大安區"],
    "臺南市": ["中西區", "東區", "南區", "北區", "安平區", "安南區", "永康區", "歸仁區", "新化區", "左鎮區", "玉井區", "楠西區", "南化區", "仁德區", "關廟區", "龍崎區", "官田區", "麻豆區", "佳里區", "西港區", "七股區", "將軍區", "學甲區", "北門區", "新營區", "後壁區", "白河區", "東山區", "六甲區", "下營區", "柳營區", "鹽水區", "善化區", "大內區", "山上區", "新市區", "安定區"],
    "高雄市": ["新興區", "前金區", "苓雅區", "鹽埕區", "鼓山區", "旗津區", "前鎮區", "三民區", "楠梓區", "小港區", "左營區", "仁武區", "大社區", "岡山區", "路竹區", "阿蓮區", "田寮區", "燕巢區", "橋頭區", "梓官區", "彌陀區", "永安區", "湖內區", "鳳山區", "大寮區", "林園區", "鳥松區", "大樹區", "旗山區", "美濃區", "六龜區", "內門區", "杉林區", "甲仙區", "桃源區", "那瑪夏區", "茂林區", "茄萣區"],
    "基隆市": ["仁愛區", "信義區", "中正區", "中山區", "安樂區", "暖暖區", "七堵區"],
    "新竹市": ["東區", "北區", "香山區"],
    "嘉義市": ["東區", "西區"],
    "新竹縣": ["竹北市", "竹東鎮", "新埔鎮", "關西鎮", "湖口鄉", "新豐鄉", "芎林鄉", "橫山鄉", "北埔鄉", "寶山鄉", "峨眉鄉", "尖石鄉", "五峰鄉"],
    "苗栗縣": ["苗栗市", "頭份市", "竹南鎮", "後龍鎮", "通霄鎮", "苑裡鎮", "卓蘭鎮", "造橋鄉", "西湖鄉", "頭屋鄉", "公館鄉", "銅鑼鄉", "三義鄉", "大湖鄉", "獅潭鄉", "三灣鄉", "南庄鄉", "泰安鄉"],
    "彰化縣": ["彰化市", "員林市", "和美鎮", "鹿港鎮", "溪湖鎮", "二林鎮", "田中鎮", "北斗鎮", "花壇鄉", "芬園鄉", "大村鄉", "永靖鄉", "伸港鄉", "線西鄉", "福興鄉", "秀水鄉", "埔心鄉", "埔鹽鄉", "大城鄉", "芳苑鄉", "竹塘鄉", "社頭鄉", "二水鄉", "田尾鄉", "埤頭鄉", "溪州鄉"],
    "南投縣": ["南投市", "埔里鎮", "草屯鎮", "竹山鎮", "集集鎮", "名間鄉", "鹿谷鄉", "中寮鄉", "魚池鄉", "國姓鄉", "水里鄉", "信義鄉", "仁愛鄉"],
    "雲林縣": ["斗六市", "斗南鎮", "虎尾鎮", "西螺鎮", "土庫鎮", "北港鎮", "古坑鄉", "大埤鄉", "莿桐鄉", "林內鄉", "二崙鄉", "崙背鄉", "麥寮鄉", "東勢鄉", "褒忠鄉", "臺西鄉", "元長鄉", "四湖鄉", "口湖鄉", "水林鄉"],
    "嘉義縣": ["太保市", "朴子市", "布袋鎮", "大林鎮", "民雄鄉", "溪口鄉", "新港鄉", "六腳鄉", "東石鄉", "義竹鄉", "鹿草鄉", "水上鄉", "中埔鄉", "竹崎鄉", "梅山鄉", "番路鄉", "大埔鄉", "阿里山鄉"],
    "屏東縣": ["屏東市", "潮州鎮", "東港鎮", "恆春鎮", "萬丹鄉", "長治鄉", "麟洛鄉", "九如鄉", "里港鄉", "鹽埔鄉", "高樹鄉", "萬巒鄉", "內埔鄉", "竹田鄉", "新埤鄉", "枋寮鄉", "新園鄉", "崁頂鄉", "林邊鄉", "南州鄉", "佳冬鄉", "琉球鄉", "車城鄉", "滿州鄉", "枋山鄉", "三地門鄉", "霧臺鄉", "瑪家鄉", "泰武鄉", "來義鄉", "春日鄉", "獅子鄉", "牡丹鄉"],
    "宜蘭縣": ["宜蘭市", "羅東鎮", "蘇澳鎮", "頭城鎮", "礁溪鄉", "壯圍鄉", "員山鄉", "冬山鄉", "五結鄉", "三星鄉", "大同鄉", "南澳鄉"],
    "花蓮縣": ["花蓮市", "鳳林鎮", "玉里鎮", "新城鄉", "吉安鄉", "壽豐鄉", "光復鄉", "豐濱鄉", "瑞穗鄉", "富里鄉", "秀林鄉", "萬榮鄉", "卓溪鄉"],
    "臺東縣": ["臺東市", "成功鎮", "關山鎮", "卑南鄉", "大武鄉", "太麻里鄉", "東河鄉", "長濱鄉", "鹿野鄉", "池上鄉", "綠島鄉", "延平鄉", "海端鄉", "達仁鄉", "金峰鄉", "蘭嶼鄉"],
    "澎湖縣": ["馬公市", "湖西鄉", "白沙鄉", "西嶼鄉", "望安鄉", "七美鄉"],
    "金門縣": ["金城鎮", "金沙鎮", "金湖鎮", "金寧鄉", "烈嶼鄉", "烏坵鄉"],
    "連江縣": ["南竿鄉", "北竿鄉", "莒光鄉", "東引鄉"],
}
CITY_LIST = list(TAIWAN_DISTRICTS.keys())

# -------------------- Google Sheets 通用讀寫函式 --------------------
def fetch_sheet_data(sheet_name="vehicles"):
    try:
        resp = requests.get(GAS_URL, params={"sheet": sheet_name}, timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, list):
                return data
        st.error(f"讀取 Google 試算表（{sheet_name}）失敗：{resp.text}")
        return []
    except Exception as e:
        st.error(f"連線 Google 試算表時發生錯誤：{e}")
        return []

def post_sheet_action(payload):
    try:
        resp = requests.post(GAS_URL, json=payload, timeout=15)
        if resp.status_code == 200:
            result = resp.json()
            if result.get("status") == "ok":
                return True, result.get("message", "操作成功！")
            return False, result.get("message", "操作失敗")
        return False, f"HTTP 錯誤：{resp.status_code}"
    except Exception as e:
        return False, f"連線錯誤：{e}"

# -------------------- Google Sheets 車輛讀寫 --------------------
@st.cache_data(ttl=30)
def get_vehicles():
    rows = fetch_sheet_data("vehicles")
    vehicles = []
    for r in rows:
        plate = str(r.get("plate", "")).strip()
        if not plate:
            continue
        vehicles.append({
            "model": str(r.get("model", "")).strip(),
            "plate": plate,
            "company": str(r.get("company", "")).strip(),
            "tax_id": str(r.get("tax_id", "")).strip(),
            "seats": str(r.get("seats", "")).strip(),
            "color": str(r.get("color", "")).strip(),
            "year": str(r.get("year", "")).strip(),
            "mileage": str(r.get("mileage", "")).strip(),
            "last_service_mileage": str(r.get("last_service_mileage", "")).strip(),
            "insurance_due": str(r.get("insurance_due", "")).strip()[:10],
            "inspection_due": str(r.get("inspection_due", "")).strip()[:10],
            "inspection_mileage": str(r.get("inspection_mileage", "")).strip(),
            "status": str(r.get("status", "可排車")).strip() or "可排車",
            "notes": str(r.get("notes", "")).strip(),
        })
    vehicles.sort(key=lambda x: (x["model"], x["plate"]))
    return vehicles

def add_vehicle_to_sheet(data_dict):
    ok, msg = post_sheet_action({"action": "add", "sheet": "vehicles", "data": data_dict})
    if ok:
        get_vehicles.clear()
    return ok, msg

def update_vehicle_in_sheet(plate, data_dict):
    ok, msg = post_sheet_action({
        "action": "update", "sheet": "vehicles",
        "key_field": "plate", "key_value": plate, "data": data_dict,
    })
    if ok:
        get_vehicles.clear()
    return ok, msg

def delete_vehicle_from_sheet(plate):
    ok, msg = post_sheet_action({
        "action": "delete", "sheet": "vehicles",
        "key_field": "plate", "key_value": plate,
    })
    if ok:
        get_vehicles.clear()
    return ok, msg

# -------------------- Google Sheets 客戶讀寫 --------------------
@st.cache_data(ttl=30)
def get_customers():
    rows = fetch_sheet_data("customers")
    customers = []
    for r in rows:
        id_num = str(r.get("id_number", "")).strip()
        name = str(r.get("name", "")).strip()
        if not id_num and not name:
            continue
        customers.append({
            "id_number": id_num,
            "name": name,
            "city": str(r.get("city", "")).strip(),
            "district": str(r.get("district", "")).strip(),
            "address": str(r.get("address", "")).strip(),
            "phone": str(r.get("phone", "")).strip(),
            "phone2": str(r.get("phone2", "")).strip(),
            "fax": str(r.get("fax", "")).strip(),
            "email": str(r.get("email", "")).strip(),
            "notes": str(r.get("notes", "")).strip(),
        })
    return customers

def add_customer_to_sheet(data_dict):
    ok, msg = post_sheet_action({"action": "add", "sheet": "customers", "data": data_dict})
    if ok:
        get_customers.clear()
    return ok, msg

def update_customer_in_sheet(id_number, data_dict):
    ok, msg = post_sheet_action({
        "action": "update", "sheet": "customers",
        "key_field": "id_number", "key_value": id_number, "data": data_dict,
    })
    if ok:
        get_customers.clear()
    return ok, msg

def delete_customer_from_sheet(id_number):
    ok, msg = post_sheet_action({
        "action": "delete", "sheet": "customers",
        "key_field": "id_number", "key_value": id_number,
    })
    if ok:
        get_customers.clear()
    return ok, msg

# -------------------- SQLite 訂單資料庫 --------------------
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    cursor = conn.cursor()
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
            notes TEXT
        )
    """)
    conn.commit()
    conn.close()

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

# -------------------- 彈出視窗：新增排車（連動客戶管理） --------------------
@st.dialog("➕ 新增排車 / 預約")
def open_add_booking_dialog(active_vehicles, all_customers, default_start_date):
    if not active_vehicles:
        st.warning("目前沒有「可排車」的車輛，請先到「🚘 車輛管理」分頁新增車輛！")
        return

    plate_options = [v["plate"] for v in active_vehicles]
    f_plate = st.selectbox("選擇車號", plate_options, key="add_b_plate")
    f_status = st.selectbox("狀態", STATUS_OPTIONS, key="add_b_status")

    c1, c2 = st.columns(2)
    with c1:
        f_start_date = st.date_input("取車日期", value=default_start_date, key="add_b_sdate")
        f_start_time = st.time_input("取車時間", value=time(9, 0), key="add_b_stime")
    with c2:
        f_end_date = st.date_input("還車日期", value=default_start_date, key="add_b_edate")
        f_end_time = st.time_input("還車時間", value=time(18, 0), key="add_b_etime")

    # 連動客戶管理下拉選單
    customer_options = ["— 手動輸入新客戶 —"]
    customer_lookup = {}
    for c in all_customers:
        label = f"{c['name']}（{c['phone'] or c['id_number'] or '無電話'}）"
        customer_options.append(label)
        customer_lookup[label] = c

    selected_cust_label = st.selectbox(
        "選擇既有客戶（選取後自動帶入姓名與電話）",
        customer_options,
        key="add_b_cust_select",
    )

    if selected_cust_label != "— 手動輸入新客戶 —":
        picked = customer_lookup[selected_cust_label]
        default_name = picked["name"]
        default_phone = picked["phone"]
    else:
        default_name = ""
        default_phone = ""

    f_loc = st.text_input("地點代碼/短標籤（如 K港、T港、KLOOK、長租）", key="add_b_loc")
    f_name = st.text_input("客戶姓名", value=default_name, key=f"add_b_name_{selected_cust_label}")
    f_phone = st.text_input("聯絡電話", value=default_phone, key=f"add_b_phone_{selected_cust_label}")
    f_notes = st.text_area("備註", key="add_b_notes")

    if st.button("儲存排車單", use_container_width=True, type="primary", key="add_b_submit"):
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

# -------------------- 彈出視窗：新增車輛 --------------------
@st.dialog("🚘 新增車輛至 Google 試算表")
def open_add_vehicle_dialog():
    with st.form("add_vehicle_form", clear_on_submit=True):
        c1, c2 = st.columns(2)
        with c1:
            v_model = st.text_input("車款 *（如 STARIA九座、VIOS）")
            v_company = st.selectbox("公司名字（統編自動帶入）", COMPANY_NAMES, format_func=format_company_option)
            v_seats = st.selectbox("座位數 / 車型分類", SEAT_OPTIONS)
            v_year = st.text_input("年份")
            v_last_srv = st.text_input("上次保養里程")
            v_insp_due = st.text_input("驗車到期日（如 2027-05-01）")
            v_status = st.selectbox("車輛狀態", VEHICLE_STATUS_OPTIONS)
        with c2:
            v_plate = st.text_input("車號 *（如 RAP-3871）")
            st.caption(f"對應統編：**{COMPANY_MAP.get(v_company) or '（未指定）'}**")
            v_color = st.text_input("顏色")
            v_mileage = st.text_input("目前里程數")
            v_ins_due = st.text_input("保險到期日（如 2027-05-01）")
            v_insp_mil = st.text_input("驗車里程")
        v_notes = st.text_area("備註")

        submitted = st.form_submit_button("💾 新增至試算表", use_container_width=True, type="primary")
