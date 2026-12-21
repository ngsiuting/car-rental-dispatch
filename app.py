import os
import io
import json
from datetime import datetime, date, time, timedelta
import pandas as pd
import requests
import gspread
import streamlit as st
from PIL import Image
from streamlit_drawable_canvas import st_canvas
from docxtpl import DocxTemplate
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload
from google import genai
from google.genai import types

st.set_page_config(page_title="租車排車單 & 罰單轉責系統", layout="wide")

# -------------------- Google Sheets API 設定（租車主系統） --------------------
GAS_URL = "https://script.google.com/macros/s/AKfycbyKTgLqL-0c2zaaRSGncwBzYttPWZRNCT4z-MAtHfwUXLazkUH3TqKvHtl1SzcFNaDeuw/exec"

# -------------------- Google AI (Gemini) 設定 --------------------
GEMINI_MODEL = "gemini-3.5-flash-lite"

# -------------------- Google Drive 存檔設定 --------------------
DRIVE_INTERNAL_FOLDER_ID = "1ViT3PtOPL3zYot7fAOwxEBCkTTIvxUOt"  # 租車系統_內部證件
DRIVE_CUSTOMER_FOLDER_ID = "1pY-NpFkdriTd6Aw9tFBRVdNOKvQR4DAg"  # 租車系統_客人交車

def get_gemini_client():
    api_key = ""
    if "GEMINI_API_KEY" in st.secrets:
        api_key = str(st.secrets["GEMINI_API_KEY"]).strip()
    elif os.getenv("GEMINI_API_KEY"):
        api_key = os.getenv("GEMINI_API_KEY").strip()
    if not api_key:
        return None
    return genai.Client(api_key=api_key)

@st.cache_resource
def get_drive_service():
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    if "gcp_service_account" in st.secrets:
        creds = Credentials.from_service_account_info(
            st.secrets["gcp_service_account"], scopes=scopes
        )
    else:
        creds = Credentials.from_service_account_file("credentials.json", scopes=scopes)
    return build("drive", "v3", credentials=creds)

def upload_bytes_to_drive(file_bytes, filename, mime_type, parent_folder_id):
    """上傳檔案位元組至指定 Google Drive 資料夾，回傳 (檔案ID, 檢視連結)"""
    service = get_drive_service()
    file_metadata = {"name": filename, "parents": [parent_folder_id]}
    media = MediaIoBaseUpload(io.BytesIO(file_bytes), mimetype=mime_type, resumable=True)
    uploaded = service.files().create(
        body=file_metadata,
        media_body=media,
        fields="id, webViewLink",
        supportsAllDrives=True,
    ).execute()
    return uploaded.get("id"), uploaded.get("webViewLink")

# -------------------- 紅單系統設定 --------------------
TICKET_SHEET_NAME = "罰單轉責管理總表"
TICKET_STAFF_LIST = ["Sam", "Pocky", "溫溫", "Jerry", "Sue", "紹謙"]  # 備用名單（staff 表有資料時會自動覆蓋）
BRANCH_LIST = ["左營門市", "板橋門市"]
RED_TICKET_OPTS = ["目前在燕巢", "左營已收到", "板橋已收到"]
TICKET_STATUS_OPTS = [
    "處理中",
    "待左營寄出",
    "已寄出板橋",
    "板橋已收到紅單",
    "已告知客人，待客人支付",
    "協助客人付款",
    "已印轉責單待寄",
    "已寄監理站",
    "已結案",
    "已處理",
]
TRANSFER_OPTS = ["", "是（需轉責給客人）", "否（不需轉責/公司處理）"]
PAYMENT_METHODS = ["", "轉帳", "現金", "刷卡", "LINE Pay", "TAPPAY", "其他"]

# -------------------- 固定選項設定 --------------------
STATUS_COLORS = {
    "已預約": "#3b82f6",   # 藍（未指定/其他據點預設）
    "出租中": "#10b981",   # 綠
    "已還車": "#64748b",   # 灰
    "維修中": "#ef4444",   # 紅
}
VEHICLE_STATUS_OPTIONS = ["可排車", "長租中", "停用報廢"]
VEHICLE_BRANCH_OPTIONS = ["總公司", "台北", "左營"]
BRANCH_FILTER_OPTIONS = ["全部分區", "台北", "左營", "總公司"]
SEAT_OPTIONS = ["九座", "七座", "五座", "其他"]
STORE_OPTIONS = ["未指定", "左營", "高雄", "小港", "燕巢", "板橋", "台北車站", "桃園機場"]
ROLE_OPTIONS = ["員工", "管理員"]
SOURCE_OPTIONS = ["門市訂單", "Klook", "Trip", "Gogoout", "KKday", "固得", "其他"]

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

def get_default_branch_for_user(user):
    """依員工所屬據點決定預設檢視分區"""
    if user.get("role") == "管理員":
        return "全部分區"
    store = str(user.get("store", "")).strip()
    if store in ("板橋", "台北車站", "桃園機場"):
        return "台北"
    if store in ("左營", "高雄", "小港", "燕巢"):
        return "左營"
    return "全部分區"

def get_booking_bar_colors(b):
    """依據訂單狀態與據點回傳 (背景色, 文字色)"""
    status = b.get("status", "已預約")
    if status == "已預約":
        stores = {b.get("pickup_store", ""), b.get("return_store", "")}
        if "桃園機場" in stores:
            return "#f472b6", "#111827"  # 粉色（深黑字）
        if "小港" in stores or "台北車站" in stores:
            return "#eab308", "#111827"  # 黃色（深黑字）
        if "左營" in stores or "板橋" in stores:
            return "#22c55e", "#ffffff"  # 綠色（白字）
        return STATUS_COLORS["已預約"], "#ffffff"
    return STATUS_COLORS.get(status, "#64748b"), "#ffffff"

def format_company_option(name):
    tax_id = COMPANY_MAP.get(name, "")
    return f"{name}（{tax_id}）" if tax_id else name

def match_company_tax_id(owner_name):
    name = str(owner_name or "").strip()
    if not name:
        return ""
    for comp_name, tax_id in COMPANY_MAP.items():
        if comp_name != "未指定" and (comp_name in name or comp_name[:4] in name):
            return tax_id
    if "尚御" in name: return "96776000"
    if "尚允" in name: return "96847510"
    if "尚鼎" in name: return "50850836"
    if "地然" in name: return "50802877"
    if "赫日" in name: return "83786580"
    if "赫茲" in name: return "53900070" if "國際" in name else "23384513"
    return ""

# -------------------- 電話與數值防呆 --------------------
def fix_phone(val):
    s = str(val).strip()
    if s.startswith("'"):
        s = s[1:]
    if s.isdigit() and len(s) == 9 and s.startswith("9"):
        return "0" + s
    return s

def protect_text_for_sheet(val):
    """在文字開頭補上單引號，防止 Google 試算表自動轉型或亂改日期格式"""
    s = str(val or "").strip()
    if not s:
        return ""
    return s if s.startswith("'") else "'" + s

def protect_phone_for_sheet(val):
    return protect_text_for_sheet(val)

def to_bool(val):
    return str(val).strip().upper() in ("TRUE", "1", "YES", "Y", "是", "已領", "已還")

def to_float(val):
    try:
        s = str(val).replace(",", "").strip()
        return float(s) if s else 0.0
    except ValueError:
        return 0.0

def format_customer_option(c):
    id_part = c["id_number"] or "無證號"
    phone_part = c["phone"] or "無電話"
    if c["phone2"]:
        phone_part += f" / {c['phone2']}"
    return f"{c['name']} ｜ {id_part} ｜ {phone_part}"

def parse_dt_safe(s):
    s = str(s).strip()
    if s.startswith("'"):
        s = s[1:]
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(s[:16], fmt)
        except ValueError:
            continue
    return None

def compute_booking_status(picked_up, returned, is_maintenance=False):
    if is_maintenance:
        return "維修中"
    if returned:
        return "已還車"
    if picked_up:
        return "出租中"
    return "已預約"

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

# -------------------- Google Sheets 通用讀寫函式（租車主系統） --------------------
def fetch_sheet_data(sheet_name):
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

# -------------------- Google Sheets：staff --------------------
@st.cache_data(ttl=60)
def get_staff():
    rows = fetch_sheet_data("staff")
    staff_list = []
    for r in rows:
        uname = str(r.get("username", "")).strip()
        if not uname:
            continue
        staff_list.append({
            "username": uname,
            "password": str(r.get("password", "")).strip(),
            "name": str(r.get("name", "")).strip() or uname,
            "role": str(r.get("role", "員工")).strip() or "員工",
            "store": str(r.get("store", "")).strip(),
            "active": to_bool(r.get("active", "TRUE")),
        })
    return staff_list

def add_staff_to_sheet(data_dict):
    ok, msg = post_sheet_action({"action": "add", "sheet": "staff", "data": data_dict})
    if ok: get_staff.clear()
    return ok, msg

def update_staff_in_sheet(username, data_dict):
    ok, msg = post_sheet_action({
        "action": "update", "sheet": "staff",
        "key_field": "username", "key_value": username, "data": data_dict,
    })
    if ok: get_staff.clear()
    return ok, msg

def delete_staff_from_sheet(username):
    ok, msg = post_sheet_action({
        "action": "delete", "sheet": "staff",
        "key_field": "username", "key_value": username,
    })
    if ok: get_staff.clear()
    return ok, msg

# -------------------- 員工登入驗證畫面（支援 URL 自動恢復登入） --------------------
if "current_user" not in st.session_state:
    st.session_state["current_user"] = None

if not st.session_state["current_user"] and "user" in st.query_params:
    saved_u = str(st.query_params.get("user", "")).strip()
    if saved_u:
        staff_list = get_staff()
        matched = next((s for s in staff_list if s["username"] == saved_u and s["active"]), None)
        if matched:
            st.session_state["current_user"] = matched

if not st.session_state["current_user"]:
    st.markdown("<div style='height:40px;'></div>", unsafe_allow_html=True)
    _, login_col, _ = st.columns([1.2, 1.5, 1.2])
    with login_col:
        with st.container(border=True):
            st.title("🚗 租車系統登入")
            st.caption("請輸入員工帳號與密碼以進入系統")
            with st.form("login_form"):
                in_user = st.text_input("帳號 (username)")
                in_pwd = st.text_input("密碼 (password)", type="password")
                login_btn = st.form_submit_button("🔐 登入系統", use_container_width=True, type="primary")
                if login_btn:
                    staff_list = get_staff()
                    matched = next(
                        (s for s in staff_list if s["username"] == in_user.strip() and s["password"] == in_pwd.strip()),
                        None,
                    )
                    if not matched:
                        st.error("帳號或密碼錯誤，請重新輸入！")
                    elif not matched["active"]:
                        st.error("此帳號已停用，請聯繫管理員！")
                    else:
                        st.session_state["current_user"] = matched
                        st.query_params["user"] = matched["username"]
                        st.rerun()
    st.stop()

current_user = st.session_state["current_user"]
is_admin = current_user["role"] == "管理員"
staff_name = current_user["name"]
current_username = current_user["username"]
default_branch = get_default_branch_for_user(current_user)
default_branch_idx = BRANCH_FILTER_OPTIONS.index(default_branch)

# -------------------- Google Sheets：vehicles --------------------
@st.cache_data(ttl=30)
def get_vehicles():
    rows = fetch_sheet_data("vehicles")
    vehicles = []
    for r in rows:
        plate = str(r.get("plate", "")).strip()
        if not plate:
            continue
        raw_branch = str(r.get("branch", "")).strip()
        branch = raw_branch if raw_branch in VEHICLE_BRANCH_OPTIONS else "總公司"
        vehicles.append({
            "model": str(r.get("model", "")).strip(),
            "plate": plate,
            "branch": branch,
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
    vehicles.sort(key=lambda x: (x["branch"], x["model"], x["plate"]))
    return vehicles

def add_vehicle_to_sheet(data_dict):
    ok, msg = post_sheet_action({"action": "add", "sheet": "vehicles", "data": data_dict})
    if ok: get_vehicles.clear()
    return ok, msg

def update_vehicle_in_sheet(plate, data_dict):
    ok, msg = post_sheet_action({
        "action": "update", "sheet": "vehicles",
        "key_field": "plate", "key_value": plate, "data": data_dict,
    })
    if ok: get_vehicles.clear()
    return ok, msg

def delete_vehicle_from_sheet(plate):
    ok, msg = post_sheet_action({
        "action": "delete", "sheet": "vehicles",
        "key_field": "plate", "key_value": plate,
    })
    if ok: get_vehicles.clear()
    return ok, msg

# -------------------- Google Sheets：customers --------------------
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
            "phone": fix_phone(r.get("phone", "")),
            "phone2": fix_phone(r.get("phone2", "")),
            "fax": str(r.get("fax", "")).strip(),
            "email": str(r.get("email", "")).strip(),
            "notes": str(r.get("notes", "")).strip(),
        })
    return customers

def add_customer_to_sheet(data_dict):
    ok, msg = post_sheet_action({"action": "add", "sheet": "customers", "data": data_dict})
    if ok: get_customers.clear()
    return ok, msg

def update_customer_in_sheet(id_number, data_dict):
    ok, msg = post_sheet_action({
        "action": "update", "sheet": "customers",
        "key_field": "id_number", "key_value": id_number, "data": data_dict,
    })
    if ok: get_customers.clear()
    return ok, msg

def delete_customer_from_sheet(id_number):
    ok, msg = post_sheet_action({
        "action": "delete", "sheet": "customers",
        "key_field": "id_number", "key_value": id_number,
    })
    if ok: get_customers.clear()
    return ok, msg

# -------------------- Google Sheets：bookings --------------------
@st.cache_data(ttl=30)
def get_bookings():
    rows = fetch_sheet_data("bookings")
    bookings = []
    for r in rows:
        bid = str(r.get("booking_id", "")).strip()
        plate = str(r.get("vehicle_plate", "")).strip()
        s_dt = str(r.get("start_datetime", "")).strip().lstrip("'")
        e_dt = str(r.get("end_datetime", "")).strip().lstrip("'")
        if not bid or not plate or not parse_dt_safe(s_dt) or not parse_dt_safe(e_dt):
            continue
        picked = to_bool(r.get("picked_up", ""))
        ret = to_bool(r.get("returned", ""))
        raw_status = str(r.get("status", "")).strip()
        status = "維修中" if raw_status == "維修中" else compute_booking_status(picked, ret)
        bookings.append({
            "booking_id": bid,
            "vehicle_plate": plate,
            "start_datetime": s_dt[:16],
            "end_datetime": e_dt[:16],
            "accessories": str(r.get("accessories", "")).strip(),
            "status": status,
            "picked_up": picked,
            "pickup_datetime": str(r.get("pickup_datetime", "")).strip().lstrip("'")[:16],
            "pickup_mileage": str(r.get("pickup_mileage", "")).strip(),
            "pickup_store": str(r.get("pickup_store", "")).strip(),
            "pickup_staff": str(r.get("pickup_staff", "")).strip(),
            "returned": ret,
            "return_datetime": str(r.get("return_datetime", "")).strip().lstrip("'")[:16],
            "return_mileage": str(r.get("return_mileage", "")).strip(),
            "return_store": str(r.get("return_store", "")).strip(),
            "return_staff": str(r.get("return_staff", "")).strip(),
            "customer_id_number": str(r.get("customer_id_number", "")).strip(),
            "customer_name": str(r.get("customer_name", "")).strip(),
            "phone": fix_phone(r.get("phone", "")),
            "rent_city": str(r.get("rent_city", "")).strip(),
            "rent_district": str(r.get("rent_district", "")).strip(),
            "location_code": str(r.get("location_code", "")).strip(),
            "source": str(r.get("source", "門市訂單")).strip() or "門市訂單",
            "platform_order_id": str(r.get("platform_order_id", "")).strip(),
            "total_rent": str(r.get("total_rent", "")).strip(),
            "deposit": str(r.get("deposit", "")).strip(),
            "balance": str(r.get("balance", "")).strip(),
            "accessory_value": str(r.get("accessory_value", "")).strip(),
            "overtime_fee": str(r.get("overtime_fee", "")).strip(),
            "fuel_fee": str(r.get("fuel_fee", "")).strip(),
            "repair_fee": str(r.get("repair_fee", "")).strip(),
            "loss_of_use_fee": str(r.get("loss_of_use_fee", "")).strip(),
            "depreciation_fee": str(r.get("depreciation_fee", "")).strip(),
            "tax_fee": str(r.get("tax_fee", "")).strip(),
            "accessory_damage_fee": str(r.get("accessory_damage_fee", "")).strip(),
            "notes": str(r.get("notes", "")).strip(),
        })
    bookings.sort(key=lambda x: x["start_datetime"])
    return bookings

def has_conflict(bookings, plate, start_dt_str, end_dt_str, exclude_id=None):
    ns = parse_dt_safe(start_dt_str)
    ne = parse_dt_safe(end_dt_str)
    if not ns or not ne:
        return False
    for b in bookings:
        if exclude_id and b["booking_id"] == exclude_id:
            continue
        if b["vehicle_plate"] != plate or b["status"] == "已還車":
            continue
        bs = parse_dt_safe(b["start_datetime"])
        be = parse_dt_safe(b["end_datetime"])
        if bs and be and not (ne <= bs or ns >= be):
            return True
    return False

def add_booking_to_sheet(data_dict):
    ok, msg = post_sheet_action({"action": "add", "sheet": "bookings", "data": data_dict})
    if ok: get_bookings.clear()
    return ok, msg

def update_booking_in_sheet(booking_id, data_dict):
    ok, msg = post_sheet_action({
        "action": "update", "sheet": "bookings",
        "key_field": "booking_id", "key_value": booking_id, "data": data_dict,
    })
    if ok: get_bookings.clear()
    return ok, msg

def delete_booking_from_sheet(booking_id):
    ok, msg = post_sheet_action({
        "action": "delete", "sheet": "bookings",
        "key_field": "booking_id", "key_value": booking_id,
    })
    if ok: get_bookings.clear()
    return ok, msg

def generate_booking_id():
    return f"B{datetime.now().strftime('%Y%m%d%H%M%S')}"

# -------------------- 紅單系統：Google 試算表連線 (gspread) --------------------
@st.cache_resource
def get_ticket_sheet():
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    if "gcp_service_account" in st.secrets:
        creds = Credentials.from_service_account_info(
            st.secrets["gcp_service_account"], scopes=scopes
        )
    else:
        creds = Credentials.from_service_account_file("credentials.json", scopes=scopes)
    client = gspread.authorize(creds)
    return client.open(TICKET_SHEET_NAME).sheet1

def load_ticket_data():
    sheet = get_ticket_sheet()
    all_values = sheet.get_all_values()
    if len(all_values) < 2:
        return pd.DataFrame()
    raw_headers = [str(h).strip() for h in all_values[0]]
    headers = []
    seen = {}
    for i, h in enumerate(raw_headers):
        name = h if h else f"未命名_{i+1}"
        if name in seen:
            seen[name] += 1
            name = f"{name}_{seen[name]}"
        else:
            seen[name] = 1
        headers.append(name)
    rows = [r + [""] * (len(headers) - len(r)) for r in all_values[1:]]
    df = pd.DataFrame(rows, columns=headers)
    if not df.empty:
        df["row_idx"] = df.index + 2
        for col in [
            "左營取單時間", "寄出備註", "寄出時間", "到案日", "車主名稱", "車主統編",
            "罰單金額", "通知客人支付時間", "客人支付時間", "客人支付方式",
            "客人支付金額", "我方繳費時間", "請款時間",
        ]:
            if col not in df.columns:
                df[col] = ""
    return df

def render_ticket_card(row, sheet, section_prefix, all_customers, staff_opts):
    r = int(row["row_idx"])
    pickup_time = row["左營取單時間"] if row["左營取單時間"] else "尚未記錄"
    raw_due = str(row["到案日"]).strip()
    due_date_val = None
    days_left = None
    due_badge = "未設定"
    if raw_due:
        try:
            due_date_val = datetime.strptime(raw_due, "%Y-%m-%d").date()
            days_left = (due_date_val - (datetime.utcnow() + timedelta(hours=8)).date()).days
            if days_left < 0:
                due_badge = f"🔴 {raw_due}（已逾期 {-days_left} 天！）"
            elif days_left <= 14:
                due_badge = f"🔴 {raw_due}（剩 {days_left} 天！急件）"
            else:
                due_badge = f"{raw_due}（剩 {days_left} 天）"
        except ValueError:
            due_badge = raw_due

    title = (
        f"【{row['目前進度']}】 {row['來源分店']} ｜ "
        f"專員：{row['負責專員']} ｜ 車號：{row['車號']} ｜ "
        f"單號：{row['單號']} ｜ 到案日：{due_badge}（左營取單：{pickup_time}）"
    )

    with st.expander(title, expanded=True):
        if days_left is not None and days_left <= 14:
            if days_left < 0:
                st.error(f"⚠️ **紅單已逾期 {-days_left} 天！**（到案日：{raw_due}），請立即優先處理！")
            else:
                st.error(f"⚠️ **紅單即將到期（剩餘 {days_left} 天）！**（到案日：{raw_due}），請於兩週內優先處理！")

        col_s, col_a, col_b, col_c = st.columns(4)
        card_staff_opts = list(staff_opts)
        raw_staff = str(row["負責專員"]).strip()
        if raw_staff and raw_staff not in card_staff_opts:
            card_staff_opts.append(raw_staff)
        curr_staff = raw_staff if raw_staff in card_staff_opts else card_staff_opts[0]
        new_staff = col_s.selectbox("負責專員（可改派）", card_staff_opts, index=card_staff_opts.index(curr_staff), key=f"{section_prefix}_staff_{r}")

        curr_red = row["是否收到紅單"] if row["是否收到紅單"] in RED_TICKET_OPTS else "目前在燕巢"
        new_red = col_a.selectbox("是否收到紅單", RED_TICKET_OPTS, index=RED_TICKET_OPTS.index(curr_red), key=f"{section_prefix}_red_{r}")
        curr_status = row["目前進度"] if row["目前進度"] in TICKET_STATUS_OPTS else "處理中"
        new_status = col_b.selectbox("目前進度", TICKET_STATUS_OPTS, index=TICKET_STATUS_OPTS.index(curr_status), key=f"{section_prefix}_status_{r}")
        curr_transfer = row["是否需轉責"] if row["是否需轉責"] in TRANSFER_OPTS else ""
        new_transfer = col_c.selectbox("是否需要轉責", TRANSFER_OPTS, index=TRANSFER_OPTS.index(curr_transfer), key=f"{section_prefix}_trans_{r}")

        d_col1, d_col2 = st.columns([1.5, 2.5])
        selected_due_date = d_col1.date_input("📅 紅單到案日（到期日）", value=due_date_val, format="YYYY-MM-DD", key=f"{section_prefix}_due_{r}")
        new_due_str = selected_due_date.strftime("%Y-%m-%d") if selected_due_date else ""
        if days_left is not None and days_left <= 14:
            d_col2.markdown(f"<br><span style='color:#d93025; font-weight:bold;'>🔴 注意：距離到期僅剩 {days_left} 天（2 週內急件）</span>", unsafe_allow_html=True)

        st.markdown("##### 💬 通知客人訊息（點右上角即可一鍵複製）")
        msg_col1, msg_col2 = st.columns([1.2, 2.8])
        default_amount = str(row.get("罰單金額", "")).strip() or "1200"
        msg_amount = msg_col1.text_input("罰單金額（AI 自動帶入，可微調）", value=default_amount, key=f"{section_prefix}_msg_amt_{r}")
        if selected_due_date:
            pay_deadline = selected_due_date - timedelta(days=14)
            roc_deadline = f"{pay_deadline.year - 1911}/{pay_deadline.strftime('%m/%d')}"
        else:
            roc_deadline = "YYY/MM/DD"

        plate_str = str(row.get("車號", "")).strip()
        vio_time_str = str(row.get("違規時間", "")).strip()
        owner_name_for_msg = str(row.get("車主名稱", "")).strip()
        tax_id_for_msg = str(row.get("車主統編", "")).strip() or match_company_tax_id(owner_name_for_msg)

        customer_msg = (
            f"您好，您有於向本公司承租車輛{plate_str}，有收到您在{vio_time_str}的違規罰單，照片提供給您看。\n\n"
            f"請於{roc_deadline}前至四大超商完成補單並繳費，若期限內未繳納，此罰單將移轉到您的名下，提醒您記點達6點會被吊銷駕照唷!\n\n"
            f'於四大超商多功能事務機輸入"車號"及"統編"即可完成補單唷!\n'
            f"車號：{plate_str}\n"
            f"統編：{tax_id_for_msg}\n"
            f"罰單金額：NT${msg_amount}"
        )
        msg_col2.code(customer_msg, language="text")

        mail_note = str(row["寄出備註"])
        if new_status in ["已寄出板橋", "板橋已收到紅單"] or mail_note or row["寄出時間"]:
            st.markdown("##### 📦 寄出備註（左營寄出板橋紅單 / 寄件單號紀錄）")
            m1, m2 = st.columns([3, 1.2])
            mail_note = m1.text_input("寄出備註", value=mail_note, placeholder="例如：12/19 郵局掛號寄板橋，單號 1234567890", key=f"{section_prefix}_mail_note_{r}")
            m2.text_input("寄出時間", value=str(row["寄出時間"]) if row["寄出時間"] else "尚未記錄", disabled=True, key=f"{section_prefix}_mail_time_show_{r}")

        notify_pay_time = str(row.get("通知客人支付時間", "")).strip()
        cust_pay_time = str(row.get("客人支付時間", "")).strip()
        cust_pay_method = str(row.get("客人支付方式", "")).strip()
        cust_pay_amount = str(row.get("客人支付金額", "")).strip()
        our_pay_time = str(row.get("我方繳費時間", "")).strip()
        claim_time = str(row.get("請款時間", "")).strip()

        if new_status == "協助客人付款" or any([notify_pay_time, cust_pay_time, cust_pay_method, cust_pay_amount, our_pay_time, claim_time]):
            st.markdown("##### 💳 協助客人付款紀錄與統計")
            def _parse_date(val):
                s = str(val or "").strip()
                if not s: return None
                try: return datetime.strptime(s[:10], "%Y-%m-%d").date()
                except ValueError: return None

            p1, p2, p3 = st.columns(3)
            nd = p1.date_input("1. 通知客人支付日期", value=_parse_date(notify_pay_time), format="YYYY-MM-DD", key=f"{section_prefix}_npay_{r}")
            notify_pay_time = nd.strftime("%Y-%m-%d") if nd else ""
            cd = p2.date_input("2. 客人支付日期", value=_parse_date(cust_pay_time), format="YYYY-MM-DD", key=f"{section_prefix}_cpay_{r}")
            cust_pay_time = cd.strftime("%Y-%m-%d") if cd else ""
            cust_pay_method = p3.selectbox("3. 客人支付方式", PAYMENT_METHODS, index=PAYMENT_METHODS.index(cust_pay_method) if cust_pay_method in PAYMENT_METHODS else 0, key=f"{section_prefix}_pmeth_{r}")

            p4, p5, p6 = st.columns(3)
            cust_pay_amount = p4.text_input("4. 客人支付金額", value=cust_pay_amount or msg_amount, key=f"{section_prefix}_pamt_{r}")
            od = p5.date_input("5. 我們什麼時候繳費（日期）", value=_parse_date(our_pay_time), format="YYYY-MM-DD", key=f"{section_prefix}_opay_{r}")
            our_pay_time = od.strftime("%Y-%m-%d") if od else ""
            cld = p6.date_input("6. 請款日期", value=_parse_date(claim_time), format="YYYY-MM-DD", key=f"{section_prefix}_claimt_{r}")
            claim_time = cld.strftime("%Y-%m-%d") if cld else ""

        driver_name = str(row["駕駛人姓名"])
        driver_id = ""
        driver_phone = ""
        owner_name = str(row.get("車主名稱", "")).strip()
        owner_id = str(row.get("車主統編", "")).strip() or match_company_tax_id(owner_name)

        if new_transfer == "是（需轉責給客人）":
            st.markdown("##### 📝 填寫歸責駕駛人（客人）資料（已連動客戶管理）")
            cust_opts = ["— 手動輸入 / 維持目前 —"]
            cust_map = {}
            for c in all_customers:
                lbl = format_customer_option(c)
                cust_opts.append(lbl)
                cust_map[lbl] = c
            picked_lbl = st.selectbox("🔍 快速選取既有客戶（自動帶入姓名/證號/電話）", cust_opts, key=f"{section_prefix}_csel_{r}")
            if picked_lbl != "— 手動輸入 / 維持目前 —":
                pc = cust_map[picked_lbl]
                def_dname, def_did, def_dphone = pc["name"], pc["id_number"], pc["phone"]
            else:
                def_dname, def_did, def_dphone = driver_name, "", ""

            d1, d2, d3 = st.columns(3)
            driver_name = d1.text_input("駕駛人姓名", value=def_dname, key=f"{section_prefix}_dname_{r}_{picked_lbl}")
            driver_id = d2.text_input("駕駛人身分(居留)證字號/護照", value=def_did, key=f"{section_prefix}_did_{r}_{picked_lbl}")
            driver_phone = d3.text_input("駕駛人電話", value=def_dphone, key=f"{section_prefix}_dphone_{r}_{picked_lbl}")

            o1, o2 = st.columns(2)
            owner_name = o1.text_input("原被通知人姓名/公司名稱", value=owner_name, key=f"{section_prefix}_oname_{r}")
            auto_tax = owner_id if owner_id else match_company_tax_id(owner_name)
            owner_id = o2.text_input("原被通知人統編/證號", value=auto_tax, key=f"{section_prefix}_oid_{r}")

        btn1, btn2 = st.columns([1, 2])
        if btn1.button("💾 儲存進度與資料", key=f"{section_prefix}_save_{r}"):
            if new_status == "已寄出板橋":
                sheet.update_cell(r, 3, "板橋門市")
                if not row["寄出時間"]:
                    sheet.update_cell(r, 16, datetime.now().strftime("%Y-%m-%d %H:%M"))
            sheet.update_cell(r, 8, new_staff)
            sheet.update_cell(r, 9, new_red)
            sheet.update_cell(r, 10, new_status)
            sheet.update_cell(r, 11, new_transfer)
            sheet.update_cell(r, 12, driver_name)
            sheet.update_cell(r, 13, f"{driver_id} / {driver_phone}")
            sheet.update_cell(r, 15, mail_note)
            sheet.update_cell(r, 17, new_due_str)
            sheet.update_cell(r, 18, owner_name)
            sheet.update_cell(r, 19, owner_id)
            sheet.update_cell(r, 20, msg_amount)
            sheet.update_cell(r, 21, notify_pay_time)
            sheet.update_cell(r, 22, cust_pay_time)
            sheet.update_cell(r, 23, cust_pay_method)
            sheet.update_cell(r, 24, cust_pay_amount)
            sheet.update_cell(r, 25, our_pay_time)
            sheet.update_cell(r, 26, claim_time)
            st.success("✅ 已更新至 Google 試算表！")
            st.rerun()

        if new_transfer == "是（需轉責給客人）":
            if btn2.button("📄 生成歸責實際駕駛人申請書 (Word)", key=f"{section_prefix}_pdf_{r}", type="primary"):
                if not os.path.exists("template.docx"):
                    st.error("找不到 template.docx 範本檔！")
                else:
                    now = datetime.now()
                    apply_date = f"{now.year - 1911} 年 {now.month} 月 {now.day} 日"
                    doc = DocxTemplate("template.docx")
                    doc.render({
                        "apply_date": apply_date, "plate_no": str(row["車號"]), "ticket_no": str(row["單號"]),
                        "owner_name": owner_name, "owner_id": owner_id, "owner_phone": "07-345-7900",
                        "driver_name": driver_name, "driver_id": driver_id, "driver_phone": driver_phone,
                    })
                    tmp_docx = f"temp_{row['案件編號']}.docx"
                    doc.save(tmp_docx)
                    dl_name = f"歸責申請書_{row['車號']}_{driver_name}.docx"
                    with open(tmp_docx, "rb") as f:
                        st.download_button(
                            label=f"⬇️ 點擊下載 {dl_name}", data=f.read(), file_name=dl_name,
                            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                            key=f"{section_prefix}_dl_{r}",
                        )
                    os.remove(tmp_docx)

# -------------------- 彈出視窗：新增排車 / 預約 --------------------
@st.dialog("➕ 新增訂單 / 預約")
def open_add_booking_dialog(active_vehicles, all_customers, all_bookings, default_start_date):
    if not active_vehicles:
        st.warning("目前沒有「可排車」的車輛，請先聯繫管理員新增車輛！")
        return
    st.markdown("##### 1. 車輛、來源與預約明細")
    s1, s2 = st.columns(2)
    with s1:
        f_source = st.selectbox("訂單來源 *", SOURCE_OPTIONS, key="nb_source")
    with s2:
        f_platform_id = st.text_input(
            "平台訂單編號",
            placeholder="非門市訂單建議填寫" if f_source != "門市訂單" else "門市訂單可免填",
            key="nb_platform_id",
        )

    c1, c2 = st.columns(2)
    with c1:
        f_plate = st.selectbox("選擇車號 *", [v["plate"] for v in active_vehicles], key="nb_plate")
        f_start_date = st.date_input("預約取車日期", value=default_start_date, key="nb_sd")
        f_start_time = st.time_input("預約取車時間", value=time(9, 0), key="nb_st")
    with c2:
        is_maint = st.checkbox("設為維修單（紅色）", value=False, key="nb_maint")
        f_end_date = st.date_input("預約還車日期", value=default_start_date, key="nb_ed")
        f_end_time = st.time_input("預約還車時間", value=time(18, 0), key="nb_et")

    st1, st2 = st.columns(2)
    with st1:
        f_pk_store = st.selectbox("取車地點（借出店）", STORE_OPTIONS, key="nb_pk_store")
    with st2:
        f_rt_store = st.selectbox("還車地點（還車店）", STORE_OPTIONS, key="nb_rt_store")

    f_acc = st.text_input("其他配件", key="nb_acc")

    st.markdown("##### 2. 租用人資訊")
    customer_options = ["— 手動輸入新客戶 —"]
    customer_lookup = {}
    for c in all_customers:
        lbl = format_customer_option(c)
        customer_options.append(lbl)
        customer_lookup[lbl] = c
    sel_cust = st.selectbox("選擇既有客戶（可直接打字輸入姓名 / 身分證 / 電話搜尋）", customer_options, key="nb_cust_sel")
    if sel_cust != "— 手動輸入新客戶 —":
        p = customer_lookup[sel_cust]
        d_id, d_name, d_phone = p["id_number"], p["name"], p["phone"]
        d_city = p["city"] if p["city"] in CITY_LIST else "未指定"
        d_dist = p["district"]
    else:
        d_id, d_name, d_phone, d_city, d_dist = "", "", "", "未指定", "未指定"

    u1, u2 = st.columns(2)
    with u1:
        f_name = st.text_input("租用者姓名", value=d_name, key=f"nb_nm_{sel_cust}")
        f_cid = st.text_input("身分證字號", value=d_id, key=f"nb_cid_{sel_cust}")
    with u2:
        f_phone = st.text_input("聯絡電話", value=d_phone, key=f"nb_ph_{sel_cust}")
        f_loc_code = st.text_input(
            "排車表短標籤（留空自動帶入來源）",
            placeholder=f_source if f_source != "門市訂單" else (f_pk_store if f_pk_store != "未指定" else "如 左營"),
            key="nb_loc_code",
        )

    l1, l2 = st.columns(2)
    with l1:
        f_city = st.selectbox("租用地點（縣市）", CITY_LIST, index=CITY_LIST.index(d_city), key=f"nb_ct_{sel_cust}")
    with l2:
        dists = TAIWAN_DISTRICTS.get(f_city, ["未指定"])
        di = dists.index(d_dist) if d_dist in dists else 0
        f_dist = st.selectbox("租用地點（鄉鎮區）", dists, index=di, key=f"nb_ds_{sel_cust}_{f_city}")

    st.markdown("##### 3. 金額與備註")
    m1, m2, m3 = st.columns(3)
    with m1: f_rent = st.text_input("租金總額", value="0", key="nb_rent")
    with m2: f_dep = st.text_input("訂金", value="0", key="nb_dep")
    with m3:
        bal_val = max(to_float(f_rent) - to_float(f_dep), 0.0)
        st.text_input("餘款（自動計算）", value=str(int(bal_val)) if bal_val.is_integer() else str(bal_val), disabled=True, key="nb_bal_disp")
    f_notes = st.text_area("備註", key="nb_notes")

    if st.button("💾 建立預約訂單（寫入 Google 試算表）", use_container_width=True, type="primary", key="nb_submit"):
        s_str = f"{f_start_date.isoformat()} {f_start_time.strftime('%H:%M')}"
        e_str = f"{f_end_date.isoformat()} {f_end_time.strftime('%H:%M')}"
        if e_str <= s_str:
            st.error("還車時間必須晚於取車時間！")
        elif has_conflict(all_bookings, f_plate, s_str, e_str):
            st.error("該時段已有其他未結案訂單，請確認是否撞期！")
        else:
            bal_val = to_float(f_rent) - to_float(f_dep)
            final_loc_code = f_loc_code.strip() or (f_source if f_source != "門市訂單" else "")
            new_b = {
                "booking_id": generate_booking_id(), "vehicle_plate": f_plate,
                "start_datetime": protect_text_for_sheet(s_str),
                "end_datetime": protect_text_for_sheet(e_str),
                "accessories": f_acc.strip(),
                "status": "維修中" if is_maint else "已預約",
                "picked_up": "FALSE", "pickup_datetime": "", "pickup_mileage": "",
                "pickup_store": "" if f_pk_store == "未指定" else f_pk_store,
                "pickup_staff": "",
                "returned": "FALSE", "return_datetime": "", "return_mileage": "",
                "return_store": "" if f_rt_store == "未指定" else f_rt_store,
                "return_staff": "",
                "customer_id_number": f_cid.strip().upper(), "customer_name": f_name.strip(),
                "phone": protect_phone_for_sheet(f_phone),
                "rent_city": "" if f_city == "未指定" else f_city, "rent_district": "" if f_dist == "未指定" else f_dist,
                "location_code": final_loc_code,
                "source": f_source,
                "platform_order_id": f_platform_id.strip(),
                "total_rent": f_rent.strip(), "deposit": f_dep.strip(),
                "balance": str(int(bal_val)) if bal_val.is_integer() else str(bal_val),
                "accessory_value": "", "overtime_fee": "", "fuel_fee": "", "repair_fee": "",
                "loss_of_use_fee": "", "depreciation_fee": "", "tax_fee": "", "accessory_damage_fee": "",
                "notes": f_notes.strip(),
            }
            ok, msg = add_booking_to_sheet(new_b)
            if ok:
                st.success("已建立預約訂單！")
                st.rerun()
            else:
                st.error(msg)

# -------------------- 彈出視窗：新增車輛（僅管理員） --------------------
@st.dialog("🚘 新增車輛至 Google 試算表")
def open_add_vehicle_dialog():
    with st.form("add_vehicle_form", clear_on_submit=True):
        c1, c2 = st.columns(2)
        with c1:
            v_model = st.text_input("車款 *（如 STARIA九座、VIOS）")
            v_branch = st.selectbox("所屬分區 *", VEHICLE_BRANCH_OPTIONS)
            v_company = st.selectbox("公司名字（統編自動帶入）", COMPANY_NAMES, format_func=format_company_option)
            v_seats = st.selectbox("座位數 / 車型分類", SEAT_OPTIONS)
            v_year = st.text_input("年份")
            v_last_srv = st.text_input("上次保養里程")
            v_insp_due = st.text_input("驗車到期日（如 2027-05-01）")
        with c2:
            v_plate = st.text_input("車號 *（如 RAP-3871）")
            v_status = st.selectbox("車輛狀態", VEHICLE_STATUS_OPTIONS)
            st.caption(f"對應統編：**{COMPANY_MAP.get(v_company) or '（未指定）'}**")
            v_color = st.text_input("顏色")
            v_mileage = st.text_input("目前里程數")
            v_ins_due = st.text_input("保險到期日（如 2027-05-01）")
            v_insp_mil = st.text_input("驗車里程")
        v_notes = st.text_area("備註")
        if st.form_submit_button("💾 新增至試算表", use_container_width=True, type="primary"):
            if not v_model.strip() or not v_plate.strip():
                st.error("「車款」與「車號」為必填欄位！")
            else:
                ok, msg = add_vehicle_to_sheet({
                    "model": v_model.strip(), "plate": v_plate.strip(),
                    "branch": v_branch,
                    "company": "" if v_company == "未指定" else v_company, "tax_id": COMPANY_MAP.get(v_company, ""),
                    "seats": v_seats, "color": v_color.strip(), "year": v_year.strip(),
                    "mileage": v_mileage.strip(), "last_service_mileage": v_last_srv.strip(),
                    "insurance_due": v_ins_due.strip(), "inspection_due": v_insp_due.strip(),
                    "inspection_mileage": v_insp_mil.strip(), "status": v_status, "notes": v_notes.strip(),
                })
                if ok:
                    st.success(f"已新增 {v_plate}（{v_branch}）！")
                    st.rerun()
                else:
                    st.error(msg)

# -------------------- 彈出視窗：新增客戶 --------------------
@st.dialog("👥 新增客戶至 Google 試算表")
def open_add_customer_dialog():
    c_id = st.text_input("身分證字號 *", key="add_c_id")
    c_name = st.text_input("姓名 *", key="add_c_name")
    ac1, ac2, ac3 = st.columns([1.2, 1.2, 2.6])
    with ac1: c_city = st.selectbox("縣市", CITY_LIST, key="add_c_city")
    with ac2: c_dist = st.selectbox("鄉鎮市區", TAIWAN_DISTRICTS.get(c_city, ["未指定"]), key="add_c_dist")
    with ac3: c_addr = st.text_input("詳細地址（路/街/巷/號/樓）", key="add_c_addr")
    pc1, pc2 = st.columns(2)
    with pc1:
        c_phone = st.text_input("聯絡電話", key="add_c_phone")
        c_fax = st.text_input("傳真", key="add_c_fax")
    with pc2:
        c_phone2 = st.text_input("聯絡電話2", key="add_c_phone2")
        c_email = st.text_input("e-Mail", key="add_c_email")
    c_notes = st.text_area("備註", key="add_c_notes")
    if st.button("💾 儲存客戶資料", use_container_width=True, type="primary", key="add_c_submit"):
        if not c_id.strip() or not c_name.strip():
            st.error("「身分證字號」與「姓名」為必填欄位！")
        else:
            ok, msg = add_customer_to_sheet({
                "id_number": c_id.strip().upper(), "name": c_name.strip(),
                "city": "" if c_city == "未指定" else c_city, "district": "" if c_dist == "未指定" else c_dist,
                "address": c_addr.strip(), "phone": protect_phone_for_sheet(c_phone),
                "phone2": protect_phone_for_sheet(c_phone2), "fax": c_fax.strip(),
                "email": c_email.strip(), "notes": c_notes.strip(),
            })
            if ok:
                st.success(f"已新增客戶 {c_name}！")
                st.rerun()
            else:
                st.error(msg)

# -------------------- 彈出視窗：新增員工（僅管理員） --------------------
@st.dialog("🔐 新增員工帳號")
def open_add_staff_dialog():
    with st.form("add_staff_form", clear_on_submit=True):
        s_user = st.text_input("登入帳號 * (username)")
        s_pwd = st.text_input("登入密碼 * (password)")
        s_name = st.text_input("員工姓名 *")
        c1, c2 = st.columns(2)
        with c1: s_role = st.selectbox("權限角色", ROLE_OPTIONS)
        with c2: s_store = st.selectbox("所屬據點", STORE_OPTIONS)
        s_active = st.checkbox("啟用帳號", value=True)
        if st.form_submit_button("💾 新增員工帳號", use_container_width=True, type="primary"):
            if not s_user.strip() or not s_pwd.strip() or not s_name.strip():
                st.error("帳號、密碼、姓名皆為必填！")
            else:
                ok, msg = add_staff_to_sheet({
                    "username": s_user.strip(), "password": s_pwd.strip(), "name": s_name.strip(),
                    "role": s_role, "store": "" if s_store == "未指定" else s_store,
                    "active": "TRUE" if s_active else "FALSE",
                })
                if ok:
                    st.success(f"已新增員工 {s_name}！")
                    st.rerun()
                else:
                    st.error(msg)

# -------------------- 唯讀顯示單台車輛訊息 --------------------
def render_vehicle_readonly(v):
    company_display = f"{v['company']}（{v['tax_id']}）" if v["company"] else (v["tax_id"] or "-")
    with st.container(border=True):
        c1, c2, c3 = st.columns(3)
        with c1:
            st.markdown(f"**車款：** {v['model'] or '-'}")
            st.markdown(f"**車號：** {v['plate'] or '-'}")
            st.markdown(f"**所屬分區：** {v.get('branch', '總公司')}")
            st.markdown(f"**公司 / 統編：** {company_display}")
            st.markdown(f"**座位數 / 車型：** {v['seats'] or '-'}")
        with c2:
            st.markdown(f"**車輛狀態：** {v['status'] or '-'}")
            st.markdown(f"**顏色：** {v['color'] or '-'}")
            st.markdown(f"**年份：** {v['year'] or '-'}")
            st.markdown(f"**目前里程數：** {v['mileage'] or '-'}")
            st.markdown(f"**上次保養里程：** {v['last_service_mileage'] or '-'}")
        with c3:
            st.markdown(f"**保險到期日：** {v['insurance_due'] or '-'}")
            st.markdown(f"**驗車到期日：** {v['inspection_due'] or '-'}")
            st.markdown(f"**驗車里程：** {v['inspection_mileage'] or '-'}")
            st.markdown(f"**備註：** {v['notes'] or '-'}")

# ==================== 電子交車元件：4張證件(駕照/身分證正反面) ＋ AI辨識 ＋ Drive備份 ＋ 平板簽名板 ====================
def render_handover_panel(b, key_prefix="ho"):
    bid = b["booking_id"]
    with st.expander("📱 無紙化電子交車（證件正反面 AI 辨識 ＋ 雲端備份 ＋ 平板簽名）", expanded=False):
        ho_tab1, ho_tab2 = st.tabs(["🪪 1. 拍證件（正反面）AI 辨識 & 存檔", "✍️ 2. 客人核對與平板簽名"])

        # -------------------- 分頁 1：4張證件正反面 & Google Drive 內部備份 --------------------
        with ho_tab1:
            st.caption("iPad 點擊「Browse files」後選「拍照」即可直接開啟後鏡頭。系統會自動將已上傳的證件備份至 Google Drive「內部證件」資料夾。")

            r1c1, r1c2 = st.columns(2)
            with r1c1:
                lic_front = st.file_uploader("1️⃣ 駕照正面 *", type=["jpg", "jpeg", "png", "webp"], key=f"{key_prefix}_lf_{bid}")
                if lic_front:
                    st.image(lic_front, width=220, caption="駕照正面")
            with r1c2:
                lic_back = st.file_uploader("2️⃣ 駕照反面", type=["jpg", "jpeg", "png", "webp"], key=f"{key_prefix}_lb_{bid}")
                if lic_back:
                    st.image(lic_back, width=220, caption="駕照反面")

            r2c1, r2c2 = st.columns(2)
            with r2c1:
                id_front = st.file_uploader("3️⃣ 身分證正面", type=["jpg", "jpeg", "png", "webp"], key=f"{key_prefix}_idf_{bid}")
                if id_front:
                    st.image(id_front, width=220, caption="身分證正面")
            with r2c2:
                id_back = st.file_uploader("4️⃣ 身分證反面", type=["jpg", "jpeg", "png", "webp"], key=f"{key_prefix}_idb_{bid}")
                if id_back:
                    st.image(id_back, width=220, caption="身分證反面")

            # 判斷用來做 AI 辨識的主照片（優先用駕照正面，沒有就用身分證正面）
            ai_target_file = lic_front or id_front

            if ai_target_file:
                if st.button("🤖 AI 自動辨識證件文字資料", type="primary", key=f"{key_prefix}_ai_lic_btn_{bid}"):
                    ai_client = get_gemini_client()
                    if not ai_client:
                        st.error("尚未設定 `GEMINI_API_KEY`，無法使用 AI 辨識。")
                    else:
                        with st.spinner("Gemini AI 辨識證件中..."):
                            try:
                                img_bytes = ai_target_file.getvalue()
                                mime_type = getattr(ai_target_file, "type", None) or "image/jpeg"
                                prompt = (
                                    "你是台灣租車系統的證件辨識助手。請辨識這張台灣駕照或身分證照片，嚴格只回傳 JSON 物件（不要有 markdown ``` 標記）：\n"
                                    "{\n"
                                    '  "name": "姓名（無則空字串）",\n'
                                    '  "id_number": "身分證字號或居留證/護照號碼（大寫，無則空字串）",\n'
                                    '  "birthday": "YYYY-MM-DD（民國年請換算為西元年，無則空字串）",\n'
                                    '  "license_number": "駕照號碼/管轄編號（無則空字串）",\n'
                                    '  "address": "完整地址（無則空字串）",\n'
                                    '  "city": "縣市（例如臺北市、高雄市，無則空字串）",\n'
                                    '  "district": "鄉鎮市區（無則空字串）"\n'
                                    "}"
                                )
                                resp = ai_client.models.generate_content(
                                    model=GEMINI_MODEL,
                                    contents=[
                                        types.Part.from_bytes(data=img_bytes, mime_type=mime_type),
                                        prompt,
                                    ],
                                    config=types.GenerateContentConfig(response_mime_type="application/json"),
                                )
                                parsed = json.loads(resp.text)
                                st.session_state[f"ho_lic_data_{bid}"] = parsed
                                st.success("✅ AI 辨識完成！請確認下方結果，並按「一鍵更新與上傳備份」。")
                            except Exception as e:
                                st.error(f"AI 辨識失敗：{e}")

            lic_data = st.session_state.get(f"ho_lic_data_{bid}") or {}
            has_any_file = any([lic_front, lic_back, id_front, id_back])

            if lic_data or has_any_file:
                st.divider()
                st.markdown("##### 📝 確認資料並一鍵上傳 Google Drive 內部證件夾")
                c1, c2 = st.columns(2)
                d_name = c1.text_input("姓名", value=str(lic_data.get("name", b.get("customer_name", ""))), key=f"{key_prefix}_lnm_{bid}")
                d_id = c2.text_input("身分證/證號", value=str(lic_data.get("id_number", b.get("customer_id_number", ""))), key=f"{key_prefix}_lid_{bid}")
                c3, c4 = st.columns(2)
                d_bday = c3.text_input("出生日期", value=str(lic_data.get("birthday", "")), key=f"{key_prefix}_lbd_{bid}")
                d_addr = c4.text_input("戶籍/聯絡地址", value=str(lic_data.get("address", "")), key=f"{key_prefix}_ladr_{bid}")

                if st.button("📥 一鍵更新訂單＆上傳所有證件至 Google Drive", type="primary", key=f"{key_prefix}_apply_lic_{bid}"):
                    updated_b = dict(b)
                    updated_b["start_datetime"] = protect_text_for_sheet(b["start_datetime"])
                    updated_b["end_datetime"] = protect_text_for_sheet(b["end_datetime"])
                    updated_b["pickup_datetime"] = protect_text_for_sheet(b["pickup_datetime"])
                    updated_b["return_datetime"] = protect_text_for_sheet(b["return_datetime"])
                    updated_b["picked_up"] = "TRUE" if b["picked_up"] else "FALSE"
                    updated_b["returned"] = "TRUE" if b["returned"] else "FALSE"
                    updated_b["phone"] = protect_phone_for_sheet(b["phone"])
                    updated_b["customer_name"] = d_name.strip()
                    updated_b["customer_id_number"] = d_id.strip().upper()

                    docs_to_upload = [
                        ("駕照正面", lic_front),
                        ("駕照反面", lic_back),
                        ("身分證正面", id_front),
                        ("身分證反面", id_back),
                    ]
                    uploaded_links = []
                    upload_errors = []
                    with st.spinner("正在將證件安全上傳至 Google Drive..."):
                        for doc_label, f_obj in docs_to_upload:
                            if f_obj is not None:
                                try:
                                    mime = getattr(f_obj, "type", None) or "image/jpeg"
                                    ext = "png" if "png" in mime else "jpg"
                                    fname = f"{b['booking_id']}_{d_name.strip() or '客人'}_{d_id.strip().upper()}_{doc_label}.{ext}"
                                    _, file_url = upload_bytes_to_drive(
                                        f_obj.getvalue(), fname, mime, DRIVE_INTERNAL_FOLDER_ID
                                    )
                                    uploaded_links.append(f"【{doc_label}:{file_url}】")
                                except Exception as e:
                                    upload_errors.append(f"{doc_label}：{e}")

                    if uploaded_links:
                        updated_b["notes"] = f"{updated_b.get('notes', '')} {' '.join(uploaded_links)}".strip()

                    ok_b, msg_b = update_booking_in_sheet(bid, updated_b)

                    msg_c = ""
                    if d_id.strip():
                        c_payload = {
                            "id_number": d_id.strip().upper(),
                            "name": d_name.strip(),
                            "city": str(lic_data.get("city", "")).strip(),
                            "district": str(lic_data.get("district", "")).strip(),
                            "address": d_addr.strip(),
                            "phone": protect_phone_for_sheet(b["phone"]),
                            "phone2": "",
                            "fax": "",
                            "email": "",
                            "notes": f"生日:{d_bday}" if d_bday else "",
                        }
                        existing = any(c["id_number"] == d_id.strip().upper() for c in get_customers())
                        if existing:
                            ok_c, _ = update_customer_in_sheet(d_id.strip().upper(), c_payload)
                            msg_c = "（已更新既有客戶）" if ok_c else ""
                        else:
                            ok_c, _ = add_customer_to_sheet(c_payload)
                            msg_c = "（已新增至客戶資料庫）" if ok_c else ""

                    if upload_errors:
                        st.error("⚠️ 部分證件上傳 Google Drive 失敗：\n" + "\n".join(upload_errors))
                    elif uploaded_links:
                        st.success(f"✅ 已成功上傳 {len(uploaded_links)} 張證件至 Google Drive 內部資料夾！{msg_c}")
                    elif ok_b:
                        st.success(f"✅ 已更新訂單資料！{msg_c}")

                    if not upload_errors and ok_b:
                        st.rerun()

        # -------------------- 分頁 2：平板手寫簽名板 --------------------
        with ho_tab2:
            st.markdown(
                f"**請承租人核對以下資料無誤後，於下方框格內簽名：**\n"
                f"- 承租人：**{b['customer_name'] or '-'}**（證號：`{b['customer_id_number'] or '-'}`）\n"
                f"- 車號：**{b['vehicle_plate']}**\n"
                f"- 租期：**{b['start_datetime']} ～ {b['end_datetime']}**\n"
                f"- 租金總額：**NT$ {b['total_rent'] or '0'}**（餘款：**NT$ {b['balance'] or '0'}**）"
            )

            canvas_result = st_canvas(
                fill_color="rgba(255, 255, 255, 0)",
                stroke_width=3,
                stroke_color="#000000",
                background_color="#ffffff",
                height=180,
                width=520,
                drawing_mode="freedraw",
                key=f"{key_prefix}_sig_{bid}",
            )

            sc1, sc2 = st.columns([1.2, 2])
            if sc1.button("💾 確認並暫存簽名", type="primary", key=f"{key_prefix}_save_sig_{bid}"):
                if canvas_result.image_data is not None:
                    img = Image.fromarray(canvas_result.image_data.astype("uint8"), "RGBA")
                    buf = io.BytesIO()
                    img.save(buf, format="PNG")
                    st.session_state[f"ho_sig_bytes_{bid}"] = buf.getvalue()
                    st.success("✅ 簽名已暫存！下一步可一鍵嵌入合約書。")
                else:
                    st.warning("請先在上方簽名框內簽名。")

            sig_bytes = st.session_state.get(f"ho_sig_bytes_{bid}")
            if sig_bytes:
                sc2.image(sig_bytes, width=220, caption="已暫存的客人簽名")

# -------------------- 完整訂單編輯元件 --------------------
def render_booking_editor(b, active_vehicles, all_customers, all_bookings, key_prefix="edit"):
    bid = b["booking_id"]
    plate_options = [v["plate"] for v in active_vehicles]
    if b["vehicle_plate"] not in plate_options:
        plate_options.append(b["vehicle_plate"])
    s_dt_obj = parse_dt_safe(b["start_datetime"]) or datetime.now()
    e_dt_obj = parse_dt_safe(b["end_datetime"]) or datetime.now()

    with st.container(border=True):
        render_handover_panel(b, key_prefix=f"{key_prefix}_ho")
        st.markdown("#### 🚗 車輛、來源與產品明細")
        s1, s2 = st.columns(2)
        cur_src = b.get("source", "門市訂單")
        src_idx = SOURCE_OPTIONS.index(cur_src) if cur_src in SOURCE_OPTIONS else 0
        with s1:
            e_source = st.selectbox("訂單來源", SOURCE_OPTIONS, index=src_idx, key=f"{key_prefix}_src_{bid}")
        with s2:
            e_platform_id = st.text_input("平台訂單編號", value=b.get("platform_order_id", ""), key=f"{key_prefix}_pid_{bid}")

        v1, v2, v3 = st.columns([1.2, 1.8, 1])
        with v1: e_plate = st.selectbox("車號", plate_options, index=plate_options.index(b["vehicle_plate"]), key=f"{key_prefix}_pl_{bid}")
        with v2: e_acc = st.text_input("其他配件", value=b["accessories"], key=f"{key_prefix}_acc_{bid}")
        with v3: e_maint = st.checkbox("維修單（紅色）", value=(b["status"] == "維修中"), key=f"{key_prefix}_mt_{bid}")

        current_vehicle = next((v for v in active_vehicles if v["plate"] == e_plate), None)
        current_vehicle_mil = current_vehicle["mileage"] if current_vehicle else ""
        default_pk_mil = b["pickup_mileage"] if b["pickup_mileage"] else current_vehicle_mil

        dt1, dt2, dt3, dt4 = st.columns(4)
        with dt1: e_sd = st.date_input("預約取車日期", value=s_dt_obj.date(), key=f"{key_prefix}_sd_{bid}")
        with dt2: e_st = st.time_input("預約取車時間", value=s_dt_obj.time(), key=f"{key_prefix}_st_{bid}")
        with dt3: e_ed = st.date_input("預約還車日期", value=e_dt_obj.date(), key=f"{key_prefix}_ed_{bid}")
        with dt4: e_et = st.time_input("預約還車時間", value=e_dt_obj.time(), key=f"{key_prefix}_et_{bid}")

        st.divider()
        st.markdown("#### 📋 租賃資訊（勾選「已領」變綠色出租中；勾選「已還」變灰色已還車）")
        r_left, r_right = st.columns(2)
        with r_left:
            st.markdown("**領車資訊**")
            e_picked = st.checkbox("已領車（出租中）", value=b["picked_up"], key=f"{key_prefix}_pk_{bid}")
            if st.button("複製預約取車日期", key=f"{key_prefix}_cppk_{bid}"):
                st.session_state[f"{key_prefix}_pkdt_{bid}"] = f"{e_sd.isoformat()} {e_st.strftime('%H:%M')}"
            e_pk_dt = st.text_input("領車日期時間（YYYY-MM-DD HH:MM）", value=b["pickup_datetime"], key=f"{key_prefix}_pkdt_{bid}")
            e_pk_mil = st.text_input(f"領車公里數 (KM)｜目前車表：{current_vehicle_mil or '-'}", value=default_pk_mil, key=f"{key_prefix}_pkmi_{bid}")
            e_pk_store = st.selectbox("借出店", STORE_OPTIONS, index=STORE_OPTIONS.index(b["pickup_store"]) if b["pickup_store"] in STORE_OPTIONS else 0, key=f"{key_prefix}_pkst_{bid}")
            e_pk_staff = st.text_input("交車人", value=b["pickup_staff"] or staff_name, key=f"{key_prefix}_pksf_{bid}")
        with r_right:
            st.markdown("**還車資訊**")
            e_ret = st.checkbox("已還車（已結案）", value=b["returned"], key=f"{key_prefix}_rt_{bid}")
            if st.button("複製預約還車日期", key=f"{key_prefix}_cprt_{bid}"):
                st.session_state[f"{key_prefix}_rtdt_{bid}"] = f"{e_ed.isoformat()} {e_et.strftime('%H:%M')}"
            e_rt_dt = st.text_input("還車日期時間（YYYY-MM-DD HH:MM）", value=b["return_datetime"], key=f"{key_prefix}_rtdt_{bid}")
            e_rt_mil = st.text_input("還車公里數 (KM)（勾選已還後自動同步更新車輛最新里程）", value=b["return_mileage"], key=f"{key_prefix}_rtmi_{bid}")
            e_rt_store = st.selectbox("還車店", STORE_OPTIONS, index=STORE_OPTIONS.index(b["return_store"]) if b["return_store"] in STORE_OPTIONS else 0, key=f"{key_prefix}_rtst_{bid}")
            e_rt_staff = st.text_input("點交人", value=b["return_staff"] or staff_name, key=f"{key_prefix}_rtsf_{bid}")

        st.divider()
        st.markdown("#### 👤 租用人資訊與過去租用紀錄")
        u_left, u_right = st.columns([1.2, 1.3])
        with u_left:
            customer_options = ["— 維持目前 / 手動輸入 —"]
            customer_lookup = {}
            default_cust_idx = 0
            for idx, c in enumerate(all_customers, start=1):
                lbl = format_customer_option(c)
                customer_options.append(lbl)
                customer_lookup[lbl] = c
                if b["customer_id_number"] and c["id_number"] == b["customer_id_number"]:
                    default_cust_idx = idx
                elif default_cust_idx == 0 and b["customer_name"] and c["name"] == b["customer_name"]:
                    default_cust_idx = idx
            sel_cust = st.selectbox("選擇既有客戶（可搜尋姓名/證號/電話）", customer_options, index=default_cust_idx, key=f"{key_prefix}_csel_{bid}")
            if sel_cust != "— 維持目前 / 手動輸入 —":
                pk_c = customer_lookup[sel_cust]
                d_name, d_cid, d_phone = pk_c["name"], pk_c["id_number"], pk_c["phone"]
                d_city = pk_c["city"] if pk_c["city"] in CITY_LIST else (b["rent_city"] if b["rent_city"] in CITY_LIST else "未指定")
                d_dist = pk_c["district"] or b["rent_district"]
            else:
                d_name, d_cid, d_phone = b["customer_name"], b["customer_id_number"], b["phone"]
                d_city = b["rent_city"] if b["rent_city"] in CITY_LIST else "未指定"
                d_dist = b["rent_district"]
            e_name = st.text_input("租用者姓名", value=d_name, key=f"{key_prefix}_nm_{bid}_{sel_cust}")
            e_cid = st.text_input("身分證字號", value=d_cid, key=f"{key_prefix}_cid_{bid}_{sel_cust}")
            e_phone = st.text_input("聯絡電話", value=d_phone, key=f"{key_prefix}_ph_{bid}_{sel_cust}")
            e_loc_code = st.text_input("排車表短標籤（如 KLOOK）", value=b["location_code"], key=f"{key_prefix}_lc_{bid}")
            lc1, lc2 = st.columns(2)
            with lc1: e_city = st.selectbox("租用縣市", CITY_LIST, index=CITY_LIST.index(d_city), key=f"{key_prefix}_ct_{bid}_{sel_cust}")
            with lc2:
                dists = TAIWAN_DISTRICTS.get(e_city, ["未指定"])
                e_dist = st.selectbox("租用鄉鎮區", dists, index=dists.index(d_dist) if d_dist in dists else 0, key=f"{key_prefix}_ds_{bid}_{sel_cust}_{e_city}")

        with u_right:
            st.markdown("**過去租用紀錄（顯示最近 5 筆）**")
            history = [h for h in all_bookings if (e_cid and h["customer_id_number"] == e_cid) or (e_name and h["customer_name"] == e_name)]
            history.sort(key=lambda x: x["start_datetime"], reverse=True)
            if not history:
                st.caption("目前尚無過去租用紀錄。")
            else:
                st.dataframe([
                    {
                        "車號": h["vehicle_plate"], "狀態": h["status"],
                        "來源": h.get("source", "門市訂單"),
                        "預約日期": f"{h['start_datetime']} ~ {h['end_datetime']}",
                        "借還日期": f"{h['pickup_datetime'] or ''} ~ {h['return_datetime'] or ''}".strip() or "-",
                    } for h in history[:5]
                ], use_container_width=True, hide_index=True)

        st.divider()
        st.markdown("#### 💰 金額與還車費用")
        m_left, m_right = st.columns(2)
        with m_left:
            e_rent = st.text_input("租金總額", value=b["total_rent"], key=f"{key_prefix}_rent_{bid}")
            e_dep = st.text_input("訂金", value=b["deposit"], key=f"{key_prefix}_dep_{bid}")
            bal_calc = to_float(e_rent) - to_float(e_dep)
            bal_str = str(int(bal_calc)) if bal_calc.is_integer() else str(bal_calc)
            st.text_input("餘款（自動計算：租金 - 訂金）", value=bal_str, disabled=True, key=f"{key_prefix}_bal_{bid}")
            e_acc_val = st.text_input("配件價值", value=b["accessory_value"], key=f"{key_prefix}_av_{bid}")
        with m_right:
            e_ovt = st.text_input("逾時費用", value=b["overtime_fee"], key=f"{key_prefix}_ovt_{bid}")
            e_fuel = st.text_input("油費", value=b["fuel_fee"], key=f"{key_prefix}_fl_{bid}")
            e_rep = st.text_input("車輛維修", value=b["repair_fee"], key=f"{key_prefix}_rp_{bid}")
            e_loss = st.text_input("營業損失", value=b["loss_of_use_fee"], key=f"{key_prefix}_ls_{bid}")
            e_depr = st.text_input("折舊費用", value=b["depreciation_fee"], key=f"{key_prefix}_dp_{bid}")
            e_tax = st.text_input("營業稅", value=b["tax_fee"], key=f"{key_prefix}_tx_{bid}")
            e_admg = st.text_input("配件遺失/損壞", value=b["accessory_damage_fee"], key=f"{key_prefix}_ad_{bid}")

        e_notes = st.text_area("備註", value=b["notes"], key=f"{key_prefix}_no_{bid}")
        new_status = compute_booking_status(e_picked, e_ret, e_maint)
        st.caption(f"儲存後此筆訂單狀態將顯示為：**{new_status}**")

        del_clicked = False
        if is_admin:
            btn1, btn2 = st.columns(2)
            with btn1: save_clicked = st.button("💾 儲存更新至 Google 試算表", use_container_width=True, type="primary", key=f"{key_prefix}_save_{bid}")
            with btn2: del_clicked = st.button("🗑️ 刪除此筆訂單", use_container_width=True, key=f"{key_prefix}_del_{bid}")
        else:
            save_clicked = st.button("💾 儲存更新至 Google 試算表", use_container_width=True, type="primary", key=f"{key_prefix}_save_{bid}")

        if save_clicked:
            s_str = f"{e_sd.isoformat()} {e_st.strftime('%H:%M')}"
            e_str = f"{e_ed.isoformat()} {e_et.strftime('%H:%M')}"
            if e_str <= s_str:
                st.error("預約還車時間必須晚於取車時間！")
            elif not e_ret and has_conflict(all_bookings, e_plate, s_str, e_str, exclude_id=bid):
                st.error("更新失敗：該時段與其他未結案訂單撞期！")
            else:
                updated_b = {
                    "booking_id": bid, "vehicle_plate": e_plate,
                    "start_datetime": protect_text_for_sheet(s_str),
                    "end_datetime": protect_text_for_sheet(e_str),
                    "accessories": e_acc.strip(), "status": new_status,
                    "picked_up": "TRUE" if e_picked else "FALSE",
                    "pickup_datetime": protect_text_for_sheet(e_pk_dt),
                    "pickup_mileage": e_pk_mil.strip(), "pickup_store": "" if e_pk_store == "未指定" else e_pk_store,
                    "pickup_staff": e_pk_staff.strip(),
                    "returned": "TRUE" if e_ret else "FALSE",
                    "return_datetime": protect_text_for_sheet(e_rt_dt),
                    "return_mileage": e_rt_mil.strip(), "return_store": "" if e_rt_store == "未指定" else e_rt_store,
                    "return_staff": e_rt_staff.strip(),
                    "customer_id_number": e_cid.strip().upper(), "customer_name": e_name.strip(),
                    "phone": protect_phone_for_sheet(e_phone),
                    "rent_city": "" if e_city == "未指定" else e_city, "rent_district": "" if e_dist == "未指定" else e_dist,
                    "location_code": e_loc_code.strip(),
                    "source": e_source,
                    "platform_order_id": e_platform_id.strip(),
                    "total_rent": e_rent.strip(), "deposit": e_dep.strip(),
                    "balance": bal_str, "accessory_value": e_acc_val.strip(), "overtime_fee": e_ovt.strip(),
                    "fuel_fee": e_fuel.strip(), "repair_fee": e_rep.strip(), "loss_of_use_fee": e_loss.strip(),
                    "depreciation_fee": e_depr.strip(), "tax_fee": e_tax.strip(), "accessory_damage_fee": e_admg.strip(),
                    "notes": e_notes.strip(),
                }
                ok, msg = update_booking_in_sheet(bid, updated_b)
                if ok:
                    msg_extra = ""
                    if e_ret and e_rt_mil.strip():
                        new_mil = to_float(e_rt_mil)
                        target_v = next((v for v in active_vehicles if v["plate"] == e_plate), None)
                        if target_v and new_mil > to_float(target_v["mileage"]):
                            v_updated = dict(target_v)
                            v_updated["mileage"] = e_rt_mil.strip()
                            v_ok, _ = update_vehicle_in_sheet(e_plate, v_updated)
                            if v_ok:
                                msg_extra = f"（已同步將 {e_plate} 最新里程更新為 {e_rt_mil.strip()} KM）"
                    st.success(f"已更新訂單 {bid}（狀態：{new_status}）！{msg_extra}")
                    st.rerun()
                else:
                    st.error(msg)
        if del_clicked and is_admin:
            ok, msg = delete_booking_from_sheet(bid)
            if ok:
                if "booking_id" in st.query_params:
                    del st.query_params["booking_id"]
                st.success("已刪除訂單！")
                st.rerun()
            else:
                st.error(msg)

# -------------------- 單筆車輛編輯元件 --------------------
def render_vehicle_editor(v, key_prefix="vedit"):
    plate = v["plate"]
    current_company = v["company"] if v["company"] in COMPANY_NAMES else "未指定"
    current_branch = v.get("branch", "總公司") if v.get("branch", "總公司") in VEHICLE_BRANCH_OPTIONS else "總公司"
    with st.form(f"{key_prefix}_form_{plate}"):
        c1, c2 = st.columns(2)
        with c1:
            e_model = st.text_input("車款", value=v["model"], key=f"{key_prefix}_m_{plate}")
            e_branch = st.selectbox("所屬分區", VEHICLE_BRANCH_OPTIONS, index=VEHICLE_BRANCH_OPTIONS.index(current_branch), key=f"{key_prefix}_br_{plate}")
            e_company = st.selectbox("公司名字（統編自動帶入）", COMPANY_NAMES, index=COMPANY_NAMES.index(current_company), format_func=format_company_option, key=f"{key_prefix}_co_{plate}")
            e_seats = st.selectbox("座位數 / 車型分類", SEAT_OPTIONS, index=SEAT_OPTIONS.index(v["seats"]) if v["seats"] in SEAT_OPTIONS else 0, key=f"{key_prefix}_s_{plate}")
            e_year = st.text_input("年份", value=v["year"], key=f"{key_prefix}_y_{plate}")
            e_last_srv = st.text_input("上次保養里程", value=v["last_service_mileage"], key=f"{key_prefix}_ls_{plate}")
            e_insp_due = st.text_input("驗車到期日", value=v["inspection_due"], key=f"{key_prefix}_ind_{plate}")
        with c2:
            st.text_input("車號（不可修改）", value=plate, disabled=True, key=f"{key_prefix}_pl_{plate}")
            e_status = st.selectbox("車輛狀態", VEHICLE_STATUS_OPTIONS, index=VEHICLE_STATUS_OPTIONS.index(v["status"]) if v["status"] in VEHICLE_STATUS_OPTIONS else 0, key=f"{key_prefix}_st_{plate}")
            st.text_input("統編（依公司自動帶入）", value=COMPANY_MAP.get(e_company, v["tax_id"]), disabled=True, key=f"{key_prefix}_tx_{plate}")
            e_color = st.text_input("顏色", value=v["color"], key=f"{key_prefix}_cl_{plate}")
            e_mileage = st.text_input("目前里程數", value=v["mileage"], key=f"{key_prefix}_mi_{plate}")
            e_ins_due = st.text_input("保險到期日", value=v["insurance_due"], key=f"{key_prefix}_isd_{plate}")
            e_insp_mil = st.text_input("驗車里程", value=v["inspection_mileage"], key=f"{key_prefix}_inm_{plate}")
        e_notes = st.text_area("備註", value=v["notes"], key=f"{key_prefix}_no_{plate}")
        b1, b2 = st.columns(2)
        with b1: save_v = st.form_submit_button("💾 更新至 Google 試算表", use_container_width=True)
        with b2: del_v = st.form_submit_button("🗑️ 刪除此車輛", use_container_width=True)
        if save_v:
            ok, msg = update_vehicle_in_sheet(plate, {
                "model": e_model.strip(), "plate": plate,
                "branch": e_branch,
                "company": "" if e_company == "未指定" else e_company, "tax_id": COMPANY_MAP.get(e_company, ""),
                "seats": e_seats, "color": e_color.strip(), "year": e_year.strip(),
                "mileage": e_mileage.strip(), "last_service_mileage": e_last_srv.strip(),
                "insurance_due": e_ins_due.strip(), "inspection_due": e_insp_due.strip(),
                "inspection_mileage": e_insp_mil.strip(), "status": e_status, "notes": e_notes.strip(),
            })
            if ok:
                st.success(f"已更新 {plate}（{e_branch}）！")
                st.rerun()
            else:
                st.error(msg)
        if del_v:
            ok, msg = delete_vehicle_from_sheet(plate)
            if ok:
                if "plate" in st.query_params:
                    del st.query_params["plate"]
                st.success(f"已刪除 {plate}！")
                st.rerun()
            else:
                st.error(msg)

# -------------------- 單筆客戶編輯元件 --------------------
def render_customer_editor(c, key_prefix="cedit"):
    id_num = c["id_number"]
    cur_city = c["city"] if c["city"] in CITY_LIST else "未指定"
    ec1, ec2 = st.columns(2)
    with ec1: st.text_input("身分證字號（不可修改）", value=id_num, disabled=True, key=f"{key_prefix}_id_{id_num}")
    with ec2: e_name = st.text_input("姓名", value=c["name"], key=f"{key_prefix}_nm_{id_num}")
    ac1, ac2, ac3 = st.columns([1.2, 1.2, 2.6])
    with ac1: e_city = st.selectbox("縣市", CITY_LIST, index=CITY_LIST.index(cur_city), key=f"{key_prefix}_ct_{id_num}")
    with ac2:
        dist_options = TAIWAN_DISTRICTS.get(e_city, ["未指定"])
        e_dist = st.selectbox("鄉鎮市區", dist_options, index=dist_options.index(c["district"]) if c["district"] in dist_options else 0, key=f"{key_prefix}_ds_{id_num}")
    with ac3: e_addr = st.text_input("詳細地址", value=c["address"], key=f"{key_prefix}_ad_{id_num}")
    pc1, pc2 = st.columns(2)
    with pc1:
        e_phone = st.text_input("聯絡電話", value=c["phone"], key=f"{key_prefix}_ph1_{id_num}")
        e_fax = st.text_input("傳真", value=c["fax"], key=f"{key_prefix}_fx_{id_num}")
    with pc2:
        e_phone2 = st.text_input("聯絡電話2", value=c["phone2"], key=f"{key_prefix}_ph2_{id_num}")
        e_email = st.text_input("e-Mail", value=c["email"], key=f"{key_prefix}_em_{id_num}")
    e_notes = st.text_area("備註", value=c["notes"], key=f"{key_prefix}_no_{id_num}")

    del_c = False
    if is_admin:
        b1, b2 = st.columns(2)
        with b1: save_c = st.button("💾 更新客戶資料", use_container_width=True, key=f"{key_prefix}_save_{id_num}")
        with b2: del_c = st.button("🗑️ 刪除此客戶", use_container_width=True, key=f"{key_prefix}_del_{id_num}")
    else:
        save_c = st.button("💾 更新客戶資料", use_container_width=True, key=f"{key_prefix}_save_{id_num}")
    if save_c:
        ok, msg = update_customer_in_sheet(id_num, {
            "id_number": id_num, "name": e_name.strip(),
            "city": "" if e_city == "未指定" else e_city, "district": "" if e_dist == "未指定" else e_dist,
            "address": e_addr.strip(), "phone": protect_phone_for_sheet(e_phone),
            "phone2": protect_phone_for_sheet(e_phone2), "fax": e_fax.strip(),
            "email": e_email.strip(), "notes": e_notes.strip(),
        })
        if ok:
            st.success(f"已更新 {e_name}！")
            st.rerun()
        else:
            st.error(msg)
    if del_c and is_admin:
        ok, msg = delete_customer_from_sheet(id_num)
        if ok:
            st.success(f"已刪除 {c['name']}！")
            st.rerun()
        else:
            st.error(msg)

# -------------------- 讀取主系統資料（紅單專員動態連動 staff 表） --------------------
all_vehicles = get_vehicles()
active_vehicles = [v for v in all_vehicles if v["status"] != "停用報廢"]
all_customers = get_customers()
bookings = get_bookings()
all_staff = get_staff()
active_staff_names = [s["name"] for s in all_staff if s["active"]]
TICKET_STAFF_LIST = active_staff_names if active_staff_names else TICKET_STAFF_LIST
today = (datetime.utcnow() + timedelta(hours=8)).date()

# 先篩選出所有「待確認 / 待派車」訂單
pending_orders = [
    b for b in bookings
    if str(b.get("vehicle_plate", "")).strip() in ("待派車", "")
    and b.get("status") != "已還車"
]
pending_label = f"🔔 待確認訂單 ({len(pending_orders)})" if pending_orders else "🔔 待確認訂單"

# -------------------- 左側邊欄選單 --------------------
with st.sidebar:
    st.title("🚗 租車營運系統")
    st.caption(f"👤 **{staff_name}**（{current_user['role']}）")
    if st.button("🚪 登出", use_container_width=True, key="logout_btn"):
        st.session_state["current_user"] = None
        st.query_params.clear()
        st.rerun()

    st.divider()
    menu_options = [
        "🏠 今日待辦首頁",
        pending_label,
        "📅 30天排車單",
        "📋 區間訂單明細",
        "🚘 車輛管理",
        "👥 客戶管理",
        "🚨 罰單轉責管理",
        "🤖 AI 助手",
    ]
    if is_admin:
        menu_options.append("🔐 員工管理")

    default_menu_idx = 2 if ("plate" in st.query_params or "booking_id" in st.query_params) else 0
    selected_menu = st.radio("功能選單", menu_options, index=default_menu_idx, label_visibility="collapsed")
    st.divider()
    add_clicked = st.button("➕ 新增排車", use_container_width=True, type="primary")

NUM_DAYS = 30
weekday_map = ["一", "二", "三", "四", "五", "六", "日"]
st.title(selected_menu)

if selected_menu in ("📅 30天排車單", "📋 區間訂單明細"):
    col_date, col_range, col_branch, col_filter = st.columns([1.2, 1.4, 1.1, 1.5])
    with col_date:
        start_date = st.date_input("開始日期（往後顯示 30 天）", value=today)
    with col_range:
        end_date = start_date + timedelta(days=NUM_DAYS - 1)
        st.write(""); st.write("")
        st.caption(f"📅 區間：**{start_date.strftime('%Y/%m/%d')}** ～ **{end_date.strftime('%Y/%m/%d')}**")
    with col_branch:
        selected_branch = st.selectbox("所屬分區", BRANCH_FILTER_OPTIONS, index=default_branch_idx, key="top_branch_filter")
    branch_active_vehicles = (
        active_vehicles if selected_branch == "全部分區"
        else [v for v in active_vehicles if v.get("branch", "總公司") == selected_branch]
    )
    models = ["全部車款"] + sorted(list(set(v["model"] for v in branch_active_vehicles)))
    with col_filter:
        selected_model = st.selectbox("篩選車款", models)
else:
    start_date = today
    end_date = start_date + timedelta(days=NUM_DAYS - 1)
    selected_branch = "全部分區"
    branch_active_vehicles = active_vehicles
    selected_model = "全部車款"

if add_clicked:
    open_add_booking_dialog(active_vehicles, all_customers, bookings, start_date)

vehicles = (
    branch_active_vehicles if selected_model == "全部車款"
    else [v for v in branch_active_vehicles if v["model"] == selected_model]
)
date_list = [start_date + timedelta(days=i) for i in range(NUM_DAYS)]
window_start_dt = datetime.combine(start_date, time(0, 0))
window_end_dt = datetime.combine(end_date, time(23, 59))
total_window_minutes = NUM_DAYS * 24 * 60

# ==================== 頁面 0：今日待辦首頁 ====================
if selected_menu == "🏠 今日待辦首頁":
    tomorrow = today + timedelta(days=1)

    f_col1, f_col2 = st.columns([2.5, 2])
    with f_col1:
        st.caption(f"今天是 **{today.strftime('%Y/%m/%d')}**（週{weekday_map[today.weekday()]}）｜明天是 **{tomorrow.strftime('%Y/%m/%d')}**（週{weekday_map[tomorrow.weekday()]}）")
    with f_col2:
        home_branch = st.radio(
            "檢視分區",
            BRANCH_FILTER_OPTIONS,
            index=default_branch_idx,
            horizontal=True,
            label_visibility="collapsed",
            key="home_branch_radio",
        )

    def _is_date_match(dt_str, target_date):
        d = parse_dt_safe(dt_str)
        return d is not None and d.date() == target_date

    home_vehicles = (
        all_vehicles if home_branch == "全部分區"
        else [v for v in all_vehicles if v.get("branch", "總公司") == home_branch]
    )
    home_plate_set = {v["plate"] for v in home_vehicles}

    schedulable_plates = {v["plate"] for v in home_vehicles if v["status"] == "可排車"}
    rented_plates = {b["vehicle_plate"] for b in bookings if b["status"] == "出租中" and b["vehicle_plate"] in schedulable_plates}
    maint_plates = {b["vehicle_plate"] for b in bookings if b["status"] == "維修中" and b["vehicle_plate"] in schedulable_plates and b["vehicle_plate"] not in rented_plates}
    in_stock_plates = sorted(list(schedulable_plates - rented_plates - maint_plates))

    today_pickups = [
        b for b in bookings
        if _is_date_match(b["start_datetime"], today) and b["status"] != "維修中" and b["vehicle_plate"] in home_plate_set
    ]
    today_returns = [
        b for b in bookings
        if _is_date_match(b["end_datetime"], today) and b["status"] != "維修中" and b["vehicle_plate"] in home_plate_set
    ]
    tmr_pickups = [
        b for b in bookings
        if _is_date_match(b["start_datetime"], tomorrow) and b["status"] != "維修中" and b["vehicle_plate"] in home_plate_set
    ]
    tmr_returns = [
        b for b in bookings
        if _is_date_match(b["end_datetime"], tomorrow) and b["status"] != "維修中" and b["vehicle_plate"] in home_plate_set
    ]

    k0, k1, k2, k3, k4 = st.columns(5)
    k0.metric(
        f"🏢 {home_branch}在庫車輛",
        f"{len(in_stock_plates)} 台",
        help=f"可排車總數 {len(schedulable_plates)} - 出租中 {len(rented_plates)} - 維修中 {len(maint_plates)}",
    )
    k0.caption(f"可排 {len(schedulable_plates)} - 出租 {len(rented_plates)} - 維修 {len(maint_plates)}")
    k1.metric(f"📤 今日出車 ({today.strftime('%m/%d')})", f"{len(today_pickups)} 台")
    k2.metric(f"📥 今日還車 ({today.strftime('%m/%d')})", f"{len(today_returns)} 台")
    k3.metric(f"📤 明日出車 ({tomorrow.strftime('%m/%d')})", f"{len(tmr_pickups)} 台")
    k4.metric(f"📥 明日還車 ({tomorrow.strftime('%m/%d')})", f"{len(tmr_returns)} 台")

    with st.expander(f"🚘 查看「{home_branch}」目前在庫可調度車號（共 {len(in_stock_plates)} 台）", expanded=False):
        if not in_stock_plates:
            st.warning("目前沒有在庫車輛，所有可排車輛皆在出租中或維修中！")
        else:
            st.write("、".join([f"`{p}`" for p in in_stock_plates]))

    st.divider()

    # -------------------- 🔔 待確認訂單（Gmail 自動抓單 / 待派車） --------------------
    if pending_orders:
        st.warning(f"🔔 目前有 **{len(pending_orders)}** 筆「待確認訂單」（尚未指派車號），請盡快確認並派車！")
        for b in pending_orders:
            src_lbl = b.get("source", "其他")
            pid_lbl = f" ({b['platform_order_id']})" if b.get("platform_order_id") else ""
            store_str = f"{b['pickup_store'] or '未指定'} → {b['return_store'] or '未指定'}"
            card_title = (
                f"🆕 【{src_lbl}{pid_lbl}】 {b['start_datetime']} ~ {b['end_datetime']} ｜ "
                f"{b['customer_name'] or '-'} ｜ {store_str} ｜ 📞 {b['phone'] or '-'}"
            )
            with st.expander(card_title, expanded=True):
                render_booking_editor(b, active_vehicles, all_customers, bookings, key_prefix="home_pending")
        st.divider()

    def _toggle_prepared(b, checked):
        raw_notes = str(b.get("notes", "") or "")
        tag = "【已整理】"
        if checked:
            new_notes = raw_notes if tag in raw_notes else (f"{tag} {raw_notes}".strip())
        else:
            new_notes = raw_notes.replace(tag, "").strip()

        updated_b = dict(b)
        updated_b["start_datetime"] = protect_text_for_sheet(b["start_datetime"])
        updated_b["end_datetime"] = protect_text_for_sheet(b["end_datetime"])
        updated_b["pickup_datetime"] = protect_text_for_sheet(b["pickup_datetime"])
        updated_b["return_datetime"] = protect_text_for_sheet(b["return_datetime"])
        updated_b["picked_up"] = "TRUE" if b["picked_up"] else "FALSE"
        updated_b["returned"] = "TRUE" if b["returned"] else "FALSE"
        updated_b["phone"] = protect_phone_for_sheet(b["phone"])
        updated_b["notes"] = new_notes
        ok, msg = update_booking_in_sheet(b["booking_id"], updated_b)
        if ok:
            st.toast(f"已更新 {b['vehicle_plate']} 為：{'✅ 已整理' if checked else '⬜ 未整理'}")
            st.rerun()
        else:
            st.error(msg)

    def _render_daily_list(title, items, time_field, store_field, key_tag, show_prepare_check=False):
        st.subheader(title)
        if not items:
            st.caption("目前沒有排定車輛。")
            return
        for b in items:
            icon = "🔵" if b["status"] == "已預約" else ("🟢" if b["status"] == "出租中" else "⚪")
            t_str = b[time_field] if len(b[time_field]) >= 16 else b[time_field]
            store_str = b[store_field] or "未指定店點"
            src_str = b.get("source", "門市訂單")
            pid_str = f" ({b['platform_order_id']})" if b.get("platform_order_id") else ""

            is_prepared = "【已整理】" in str(b.get("notes", ""))
            prep_badge = " ✅ 已整理" if (show_prepare_check and is_prepared) else (" ⬜ 未整理" if show_prepare_check else "")

            label = (
                f"{icon} **{t_str}** ｜ 車號：`{b['vehicle_plate']}`{prep_badge} ｜ "
                f"【{src_str}{pid_str}】｜ {b['customer_name'] or '-'} ｜ {store_str} ｜ 📞 {b['phone'] or '-'}"
            )

            if show_prepare_check:
                chk_col, exp_col = st.columns([0.18, 0.82])
                with chk_col:
                    st.write("")
                    new_chk = st.checkbox(
                        "已整理",
                        value=is_prepared,
                        key=f"{key_tag}_prep_{b['booking_id']}",
                    )
                    if new_chk != is_prepared:
                        _toggle_prepared(b, new_chk)
                with exp_col:
                    with st.expander(label):
                        render_booking_editor(b, active_vehicles, all_customers, bookings, key_prefix=key_tag)
            else:
                with st.expander(label):
                    render_booking_editor(b, active_vehicles, all_customers, bookings, key_prefix=key_tag)

    col_t1, col_t2 = st.columns(2)
    with col_t1:
        _render_daily_list(f"📤 今天要出車（{today.strftime('%Y/%m/%d')}）", today_pickups, "start_datetime", "pickup_store", "home_tp")
    with col_t2:
        _render_daily_list(f"📥 今天要還車（{today.strftime('%Y/%m/%d')}）", today_returns, "end_datetime", "return_store", "home_tr")

    st.divider()

    col_m1, col_m2 = st.columns(2)
    with col_m1:
        _render_daily_list(
            f"📤 明天要出車（{tomorrow.strftime('%Y/%m/%d')}）",
            tmr_pickups, "start_datetime", "pickup_store", "home_mp",
            show_prepare_check=True,
        )
    with col_m2:
        _render_daily_list(f"📥 明天要還車（{tomorrow.strftime('%Y/%m/%d')}）", tmr_returns, "end_datetime", "return_store", "home_mr")

# ==================== 頁面 0.5：待確認訂單 ====================
elif selected_menu == pending_label:
    pc1, pc2 = st.columns([4, 1])
    with pc1:
        st.caption("顯示所有由 Gmail 自動抓入或尚未指派車號（車號為「待派車」或空白）的訂單")
    with pc2:
        if st.button("🔄 重新整理", use_container_width=True, key="refresh_pending"):
            get_bookings.clear()
            st.rerun()

    if not pending_orders:
        st.success("✅ 太棒了！目前沒有任何待確認訂單。")
    else:
        st.info(f"目前共有 **{len(pending_orders)}** 筆待確認訂單，請選好車號後按「儲存更新至 Google 試算表」。")
        for b in pending_orders:
            src_lbl = b.get("source", "其他")
            pid_lbl = f" ({b['platform_order_id']})" if b.get("platform_order_id") else ""
            store_str = f"{b['pickup_store'] or '未指定'} → {b['return_store'] or '未指定'}"
            card_title = (
                f"🆕 【{src_lbl}{pid_lbl}】 {b['start_datetime']} ~ {b['end_datetime']} ｜ "
                f"{b['customer_name'] or '-'} ｜ {store_str} ｜ 📞 {b['phone'] or '-'}"
            )
            with st.expander(card_title, expanded=True):
                render_booking_editor(b, active_vehicles, all_customers, bookings, key_prefix="page_pending")

# ==================== 頁面 1：30天排車單 ====================
elif selected_menu == "📅 30天排車單":
    if not vehicles:
        st.info(f"「{selected_branch}」目前沒有符合篩選條件的可排車輛。")
    else:
        st.markdown(
            """
            <div style="margin-bottom:8px; font-size:13px; line-height:1.8;">
                <span style="display:inline-block;width:12px;height:12px;background:#eab308;border-radius:2px;margin-right:4px;"></span>小港 / 台北車站（預約）
                &nbsp;&nbsp;<span style="display:inline-block;width:12px;height:12px;background:#22c55e;border-radius:2px;margin-right:4px;"></span>左營 / 板橋（預約）
                &nbsp;&nbsp;<span style="display:inline-block;width:12px;height:12px;background:#f472b6;border-radius:2px;margin-right:4px;"></span>桃園機場（預約）
                &nbsp;&nbsp;<span style="display:inline-block;width:12px;height:12px;background:#3b82f6;border-radius:2px;margin-right:4px;"></span>其他預約
                &nbsp;&nbsp;<span style="display:inline-block;width:12px;height:12px;background:#10b981;border-radius:2px;margin-right:4px;"></span>出租中
                &nbsp;&nbsp;<span style="display:inline-block;width:12px;height:12px;background:#64748b;border-radius:2px;margin-right:4px;"></span>已還車
                &nbsp;&nbsp;<span style="display:inline-block;width:12px;height:12px;background:#ef4444;border-radius:2px;margin-right:4px;"></span>維修中
                &nbsp;&nbsp;<span style="color:#64748b; font-size:12px;">（💡 點擊「車號」檢視車輛資訊，點擊「訂單長條」進行領車/還車/編輯）</span>
            </div>
            """,
            unsafe_allow_html=True,
        )
        html = """
        <style>
        .dispatch-table { width: 100%; border-collapse: collapse; font-size: 12px; text-align: center; background-color: #ffffff; color: #111827; table-layout: fixed; }
        .dispatch-table th, .dispatch-table td { border: 1px solid #cbd5e1; padding: 0; height: 38px; vertical-align: middle; }
        .dispatch-table th.weekend { background-color: #fee2e2; color: #b91c1c; }
        .dispatch-table td.model-col { font-weight: bold; background-color: #f8fafc; width: 90px; }
        .dispatch-table td.plate-col { font-weight: 600; background-color: #f1f5f9; width: 90px; }
        a.plate-link { color: #1d4ed8 !important; text-decoration: none !important; display: flex; align-items: center; justify-content: center; width: 100%; height: 100%; font-weight: 700; }
        a.plate-link:hover { background-color: #dbeafe; text-decoration: underline !important; }
        .timeline-cell { position: relative; padding: 0 !important; height: 40px; }
        .timeline-bg { display: flex; width: 100%; height: 100%; }
        .timeline-day-bg { flex: 1; border-right: 1px solid #e2e8f0; height: 100%; box-sizing: border-box; }
        .timeline-day-bg:last-child { border-right: none; }
        .timeline-day-bg.weekend-bg { background-color: #fff1f2; }
        a.booking-bar { position: absolute; top: 5px; height: 30px; text-decoration: none !important; border-radius: 4px; display: flex; align-items: center; justify-content: space-between; padding: 0 5px; font-size: 11px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; box-sizing: border-box; border: 1px solid rgba(255,255,255,0.75); z-index: 2; cursor: pointer; }
        a.booking-bar:hover { filter: brightness(1.08); z-index: 5; box-shadow: 0 2px 6px rgba(0,0,0,0.25); }
        .bar-time { font-size: 10px; font-weight: 400; opacity: 0.92; }
        .bar-label { margin: 0 auto; padding: 0 3px; }
        </style>
        <div style="overflow-x:auto;"><table class="dispatch-table"><thead><tr>
            <th rowspan="2" style="width:90px;">車款</th><th rowspan="2" style="width:90px;">車號</th>
        """
        for d_obj in date_list:
            cls = "weekend" if d_obj.weekday() >= 5 else ""
            html += f'<th class="{cls}">{weekday_map[d_obj.weekday()]}</th>'
        html += "</tr><tr>"
        for idx, d_obj in enumerate(date_list):
            cls = "weekend" if d_obj.weekday() >= 5 else ""
            lbl = f"{d_obj.month}/{d_obj.day}" if (idx == 0 or d_obj.day == 1) else f"{d_obj.day}"
            html += f'<th class="{cls}" style="font-size:11px;">{lbl}</th>'
        html += "</tr></thead><tbody>"

        grouped_vehicles = {}
        for v in vehicles: grouped_vehicles.setdefault(v["model"], []).append(v)
        bg_cells_html = '<div class="timeline-bg">' + "".join(
            f'<div class="{"timeline-day-bg weekend-bg" if d.weekday() >= 5 else "timeline-day-bg"}"></div>' for d in date_list
        ) + '</div>'

        for model_name, v_list in grouped_vehicles.items():
            for idx, v in enumerate(v_list):
                plate = v["plate"]
                html += "<tr>"
                if idx == 0: html += f'<td class="model-col" rowspan="{len(v_list)}">{model_name}</td>'
                html += f'<td class="plate-col"><a href="?user={current_username}&plate={plate}" target="_self" class="plate-link">{plate}</a></td>'
                bars_html = ""
                for b in bookings:
                    if b["vehicle_plate"] != plate: continue
                    s_dt, e_dt = parse_dt_safe(b["start_datetime"]), parse_dt_safe(b["end_datetime"])
                    if not s_dt or not e_dt or not (e_dt > window_start_dt and s_dt < window_end_dt): continue
                    cs, ce = max(s_dt, window_start_dt), min(e_dt, window_end_dt)
                    lp = ((cs - window_start_dt).total_seconds() / 60.0 / total_window_minutes) * 100.0
                    wp = max(((ce - cs).total_seconds() / 60.0 / total_window_minutes) * 100.0, 0.8)
                    color, text_color = get_booking_bar_colors(b)
                    label = b["location_code"] or (b.get("source") if b.get("source") != "門市訂單" else "") or b["customer_name"] or b["status"]
                    st_str = s_dt.strftime("%H:%M") if s_dt >= window_start_dt else ""
                    et_str = e_dt.strftime("%H:%M") if e_dt <= window_end_dt else ""
                    tooltip = f"【{b['status']}｜{b.get('source', '門市訂單')}】{b['customer_name'] or '-'}｜{b['start_datetime']} ~ {b['end_datetime']}"
                    bars_html += f'<a href="?user={current_username}&booking_id={b["booking_id"]}" target="_self" class="booking-bar" style="left:{lp:.3f}%; width:{wp:.3f}%; background:{color}; color:{text_color} !important;" title="{tooltip}"><span class="bar-time">{st_str}</span><span class="bar-label">{label}</span><span class="bar-time">{et_str}</span></a>'
                html += f'<td class="timeline-cell" colspan="{NUM_DAYS}">{bg_cells_html}{bars_html}</td></tr>'
        st.markdown(html + "</tbody></table></div>", unsafe_allow_html=True)

        selected_plate = st.query_params.get("plate")
        if selected_plate:
            selected_v = next((v for v in all_vehicles if v["plate"] == selected_plate), None)
            if selected_v:
                st.divider()
                vc1, vc2 = st.columns([4, 1])
                with vc1: st.subheader(f"🚘 車輛訊息：{selected_v['model']} ｜ {selected_v['plate']}（唯讀）")
                with vc2:
                    if st.button("✖️ 關閉車輛資訊", use_container_width=True):
                        del st.query_params["plate"]; st.rerun()
                render_vehicle_readonly(selected_v)

        selected_bid = st.query_params.get("booking_id")
        if selected_bid:
            selected_b = next((b for b in bookings if b["booking_id"] == selected_bid), None)
            if selected_b:
                st.divider()
                bc1, bc2 = st.columns([4, 1])
                with bc1: st.subheader(f"🔎 訂單管理：【{selected_b['status']}】{selected_b['vehicle_plate']} ｜ {selected_b['customer_name'] or '-'}")
                with bc2:
                    if st.button("✖️ 關閉訂單", use_container_width=True):
                        del st.query_params["booking_id"]; st.rerun()
                render_booking_editor(selected_b, active_vehicles, all_customers, bookings, key_prefix="clicked")

# ==================== 頁面 2：區間訂單明細 ====================
elif selected_menu == "📋 區間訂單明細":
    lc1, lc2 = st.columns([4, 1])
    with lc1: st.caption(f"分區：{selected_branch} ｜ 區間：{start_date.strftime('%Y/%m/%d')} ～ {end_date.strftime('%Y/%m/%d')}")
    with lc2:
        if st.button("🔄 重新整理訂單", use_container_width=True, key="refresh_bookings"):
            get_bookings.clear(); st.rerun()
    filtered_plate_set = {v["plate"] for v in vehicles}
    window_bookings = [
        b for b in bookings
        if parse_dt_safe(b["end_datetime"]) > window_start_dt and parse_dt_safe(b["start_datetime"]) < window_end_dt
        and b["vehicle_plate"] in filtered_plate_set
    ]
    if not window_bookings:
        st.info("這個區間與分區內目前還沒有排車紀錄。")
    else:
        for b in window_bookings:
            icon = "🔵" if b["status"] == "已預約" else ("🟢" if b["status"] == "出租中" else ("⚪" if b["status"] == "已還車" else "🔴"))
            src_lbl = b.get("source", "門市訂單")
            pid_lbl = f"｜單號：{b['platform_order_id']}" if b.get("platform_order_id") else ""
            with st.expander(f"{icon} 【{b['status']}｜{src_lbl}{pid_lbl}】{b['vehicle_plate']} ｜ {b['start_datetime']} ~ {b['end_datetime']} ｜ {b['customer_name'] or '-'}"):
                render_booking_editor(b, active_vehicles, all_customers, bookings, key_prefix="tab")

# ==================== 頁面 3：車輛管理 ====================
elif selected_menu == "🚘 車輛管理":
    if is_admin:
        vh1, vh2, vh3, vh4 = st.columns([2.5, 1.5, 1, 1])
        with vh1: st.caption("管理員可新增、編輯與刪除車輛（支援台北 / 左營 / 總公司分區）")
        with vh2:
            vm_branch = st.selectbox("篩選分區", BRANCH_FILTER_OPTIONS, index=0, label_visibility="collapsed", key="vm_branch_sel")
        with vh3:
            if st.button("🔄 重新整理", use_container_width=True, key="refresh_vehicles"):
                get_vehicles.clear(); st.rerun()
        with vh4:
            if st.button("➕ 新增車輛", use_container_width=True, type="primary"): open_add_vehicle_dialog()
    else:
        vh1, vh2, vh3 = st.columns([3.5, 1.5, 1])
        with vh1: st.caption("一般員工僅供查看")
        with vh2:
            vm_branch = st.selectbox("篩選分區", BRANCH_FILTER_OPTIONS, index=default_branch_idx, label_visibility="collapsed", key="vm_branch_ro")
        with vh3:
            if st.button("🔄 重新整理", use_container_width=True, key="refresh_vehicles_ro"):
                get_vehicles.clear(); st.rerun()

    display_vehicles = (
        all_vehicles if vm_branch == "全部分區"
        else [v for v in all_vehicles if v.get("branch", "總公司") == vm_branch]
    )
    st.caption(f"目前顯示 **{len(display_vehicles)}** 台車輛（分區：{vm_branch}）")
    for v in display_vehicles:
        badge = "🟢" if v["status"] == "可排車" else ("🟡" if v["status"] == "長租中" else "⚪")
        comp = f"{v['company']}（{v['tax_id']}）" if v["company"] else "未指定公司"
        br_lbl = v.get("branch", "總公司")
        with st.expander(f"{badge} 【{br_lbl}｜{v['status']}】{v['model']} ｜ {v['plate']} ｜ {comp} ｜ 里程：{v['mileage'] or '-'}"):
            if is_admin: render_vehicle_editor(v, key_prefix="vedit")
            else: render_vehicle_readonly(v)

# ==================== 頁面 4：客戶管理 ====================
elif selected_menu == "👥 客戶管理":
    cu1, cu2, cu3 = st.columns([4, 1, 1])
    with cu1: st.caption("即時連動 Google 試算表 `customers`")
    with cu2:
        if st.button("🔄 重新整理", use_container_width=True, key="refresh_customers"):
            get_customers.clear(); st.rerun()
    with cu3:
        if st.button("➕ 新增客戶", use_container_width=True, type="primary"): open_add_customer_dialog()
    search_kw = st.text_input("🔎 搜尋客戶（輸入姓名、身分證字號或電話）", key="search_customer_kw").strip()
    filtered_customers = [
        c for c in all_customers
        if not search_kw or (search_kw.lower() in c["name"].lower() or search_kw.lower() in c["id_number"].lower() or search_kw in c["phone"] or search_kw in c["phone2"])
    ]
    for c in filtered_customers:
        full_addr = f"{c['city']}{c['district']}{c['address']}".strip() or "未填寫地址"
        with st.expander(f"👤 {c['name']} ｜ {c['id_number']} ｜ 📞 {c['phone'] or '-'} ｜ 📍 {full_addr}"):
            render_customer_editor(c, key_prefix="cedit")

# ==================== 頁面 5：罰單轉責管理（專員動態連動 staff 表） ====================
elif selected_menu == "🚨 罰單轉責管理":
    tc1, tc2 = st.columns([4, 1])
    with tc1:
        st.caption(f"即時連動 `{TICKET_SHEET_NAME}`（專員連動員工管理；轉責連動客戶資料庫）")
    with tc2:
        if st.button("🔄 重新整理紅單", use_container_width=True, key="refresh_tickets"):
            st.rerun()

    try:
        t_df = load_ticket_data()
        t_sheet = get_ticket_sheet()
    except Exception as e:
        st.error(f"連線紅單試算表 `{TICKET_SHEET_NAME}` 失敗，請確認 Secrets (`gcp_service_account`) 或 `credentials.json` 是否設定正確：{e}")
        st.stop()

    if t_df.empty:
        st.info("目前紅單試算表尚無罰單資料。")
    else:
        t1, t2, t3, t4, t5 = st.tabs(
            ["🟡 待領單 / 分派", "🔵 左營處理中", "🟣 板橋處理中", "🟢 已處理案件", "📊 全公司總表查詢"]
        )
        with t1:
            pending_df = t_df[t_df["負責專員"] == ""]
            st.write(f"目前共有 **{len(pending_df)}** 張待領單紅單")
            for _, row in pending_df.iterrows():
                r = int(row["row_idx"])
                with st.container(border=True):
                    c1, c2, c3, c4 = st.columns([2, 2, 2.5, 2.5])
                    c1.markdown(f"**{row['來源分店']}**\n\n單號：`{row['單號']}`")
                    c2.markdown(f"**車號：`{row['車號']}`**\n\n{row['違規時間']}")
                    c3.markdown(f"地點：{row['違規地點']}\n\n到案日：`{row['到案日'] if row['到案日'] else '未辨識'}`")
                    with c4:
                        def_idx = TICKET_STAFF_LIST.index(staff_name) if staff_name in TICKET_STAFF_LIST else 0
                        sel_staff = st.selectbox("左營取單人員", TICKET_STAFF_LIST, index=def_idx, key=f"claim_staff_{r}")
                        sel_branch = st.selectbox("分派負責門市", BRANCH_LIST, key=f"claim_branch_{r}")
                        if st.button("🙋‍♂️ 取單並分派", key=f"claim_btn_{r}", type="primary"):
                            pickup_now = datetime.now().strftime("%Y-%m-%d %H:%M")
                            init_status = "待左營寄出" if sel_branch == "板橋門市" else "處理中"
                            t_sheet.update_cell(r, 3, sel_branch)
                            t_sheet.update_cell(r, 8, sel_staff)
                            t_sheet.update_cell(r, 10, init_status)
                            t_sheet.update_cell(r, 14, pickup_now)
                            st.success(f"✅ 已由 {sel_staff} 取單並分派給 {sel_branch}！")
                            st.rerun()

        with t2:
            zuoying_df = t_df[
                (t_df["負責專員"] != "")
                & (t_df["目前進度"] != "已處理")
                & (~t_df["目前進度"].isin(["已寄出板橋", "板橋已收到紅單"]))
                & ((t_df["來源分店"] == "左營門市") | (t_df["目前進度"] == "待左營寄出"))
            ]
            if not zuoying_df.empty:
                with st.expander("📦 批次寄出板橋（一鍵更新多張紅單）", expanded=False):
                    options_map = {
                        f"{row['車號']} ｜ {row['單號']} ｜ {row['目前進度']} (列{int(row['row_idx'])})": int(row["row_idx"])
                        for _, row in zuoying_df.iterrows()
                    }
                    selected_labels = st.multiselect("勾選要一起寄出板橋的紅單", options=list(options_map.keys()), key="batch_mail_select")
                    batch_note = st.text_input("統一填寫寄出備註", placeholder="例如：12/19 郵局掛號寄板橋，單號 1234567890", key="batch_mail_note")
                    if st.button("🚀 一鍵批次寄出板橋", type="primary", key="batch_mail_btn"):
                        if not selected_labels:
                            st.warning("請先勾選至少一張紅單！")
                        else:
                            now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
                            for label in selected_labels:
                                rr = options_map[label]
                                t_sheet.update_cell(rr, 3, "板橋門市")
                                t_sheet.update_cell(rr, 10, "已寄出板橋")
                                if batch_note: t_sheet.update_cell(rr, 15, batch_note)
                                t_sheet.update_cell(rr, 16, now_str)
                            st.success(f"✅ 已成功批次寄出 {len(selected_labels)} 張紅單至板橋！")
                            st.rerun()
            st.write(f"目前共有 **{len(zuoying_df)}** 張左營處理中")
            for _, row in zuoying_df.iterrows():
                render_ticket_card(row, t_sheet, "zy", all_customers, TICKET_STAFF_LIST)

        with t3:
            banqiao_df = t_df[
                (t_df["負責專員"] != "")
                & (t_df["目前進度"] != "已處理")
                & ((t_df["目前進度"].isin(["已寄出板橋", "板橋已收到紅單"])) | ((t_df["來源分店"] == "板橋門市") & (t_df["目前進度"] != "待左營寄出")))
            ]
            st.write(f"目前共有 **{len(banqiao_df)}** 張板橋處理中案件")
            for _, row in banqiao_df.iterrows():
                render_ticket_card(row, t_sheet, "bq", all_customers, TICKET_STAFF_LIST)

        with t4:
            done_df = t_df[t_df["目前進度"] == "已處理"]
            if done_df.empty: st.info("目前尚無已處理案件。")
            else: st.dataframe(done_df.drop(columns=["row_idx"]), use_container_width=True)

        with t5:
            st.dataframe(t_df.drop(columns=["row_idx"]), use_container_width=True)

# ==================== 頁面 6：AI 助手（截圖一鍵建單 ＋ 即時查車問答） ====================
elif selected_menu == "🤖 AI 助手":
    ai_client = get_gemini_client()
    if not ai_client:
        st.warning("⚠️ 尚未設定 `GEMINI_API_KEY`！請到 Streamlit Cloud 的 **App Settings → Secrets** 加上：\n\n```toml\nGEMINI_API_KEY = \"你的API金鑰\"\n```")
        st.stop()

    ai_tab1, ai_tab2 = st.tabs(["📸 截圖一鍵建單", "💬 即時查車與營運問答"])

    with ai_tab1:
        st.caption("上傳 Klook / Trip / Gogoout / KKday / 固得 / LINE 對話的訂單截圖，AI 會自動辨識並帶入欄位")
        uploaded_img = st.file_uploader("上傳訂單截圖（支援 PNG / JPG / JPEG / WEBP）", type=["png", "jpg", "jpeg", "webp"], key="ai_order_img")
        if uploaded_img:
            st.image(uploaded_img, width=360, caption="已上傳的截圖")
            if st.button("🤖 AI 自動辨識訂單欄位", type="primary", key="ai_parse_btn"):
                with st.spinner("Gemini AI 辨識中，請稍候..."):
                    try:
                        img_bytes = uploaded_img.getvalue()
                        mime_type = uploaded_img.type or "image/jpeg"
                        prompt = (
                            "你是一個台灣租車系統的資料擷取助手。請仔細辨識這張訂單截圖中的資訊，並嚴格只回傳 JSON 物件（不要有 markdown ``` 標記），欄位如下：\n"
                            "{\n"
                            '  "source": "只能是以下之一：門市訂單, Klook, Trip, Gogoout, KKday, 固得, 其他",\n'
                            '  "platform_order_id": "平台訂單編號（無則空字串）",\n'
                            '  "customer_name": "租用人姓名（無則空字串）",\n'
                            '  "phone": "聯絡電話（保留開頭0，無則空字串）",\n'
                            '  "start_date": "YYYY-MM-DD（無則空字串）",\n'
                            '  "start_time": "HH:MM（24小時制，無則09:00）",\n'
                            '  "end_date": "YYYY-MM-DD（無則空字串）",\n'
                            '  "end_time": "HH:MM（24小時制，無則18:00）",\n'
                            '  "pickup_store": "只能是以下之一：未指定, 左營, 高雄, 小港, 燕巢, 板橋, 台北車站, 桃園機場",\n'
                            '  "return_store": "只能是以下之一：未指定, 左營, 高雄, 小港, 燕巢, 板橋, 台北車站, 桃園機場",\n'
                            '  "total_rent": "純數字租金總額（無則0）",\n'
                            '  "notes": "其他重要備註（例如車型需求、航班編號、配件等，無則空字串）"\n'
                            "}"
                        )
                        resp = ai_client.models.generate_content(
                            model=GEMINI_MODEL,
                            contents=[
                                types.Part.from_bytes(data=img_bytes, mime_type=mime_type),
                                prompt,
                            ],
                            config=types.GenerateContentConfig(response_mime_type="application/json"),
                        )
                        parsed = json.loads(resp.text)
                        st.session_state["ai_parsed_order"] = parsed
                        st.success("✅ AI 辨識完成！請確認下方資料並選擇要指派的「車號」。")
                    except Exception as e:
                        st.error(f"AI 辨識失敗：{e}")

        if "ai_parsed_order" in st.session_state:
            p = st.session_state["ai_parsed_order"]
            st.divider()
            st.markdown("##### 📝 確認辨識結果並建立訂單")
            with st.form("ai_confirm_booking_form"):
                a1, a2, a3 = st.columns(3)
                p_src = p.get("source", "其他")
                if p_src not in SOURCE_OPTIONS:
                    p_src = "其他"
                with a1:
                    cf_source = st.selectbox("訂單來源", SOURCE_OPTIONS, index=SOURCE_OPTIONS.index(p_src))
                with a2:
                    cf_pid = st.text_input("平台訂單編號", value=str(p.get("platform_order_id", "")))
                with a3:
                    cf_plate = st.selectbox("指派車號 *", [v["plate"] for v in active_vehicles])

                b1, b2 = st.columns(2)
                def _safe_date(val, fallback):
                    try: return datetime.strptime(str(val)[:10], "%Y-%m-%d").date()
                    except Exception: return fallback
                def _safe_time(val, fallback):
                    try: return datetime.strptime(str(val)[:5], "%H:%M").time()
                    except Exception: return fallback

                with b1:
                    cf_sd = st.date_input("預約取車日期", value=_safe_date(p.get("start_date"), today))
                    cf_st = st.time_input("預約取車時間", value=_safe_time(p.get("start_time"), time(9, 0)))
                    p_pk = p.get("pickup_store", "未指定")
                    cf_pk_store = st.selectbox("取車地點（借出店）", STORE_OPTIONS, index=STORE_OPTIONS.index(p_pk) if p_pk in STORE_OPTIONS else 0)
                with b2:
                    cf_ed = st.date_input("預約還車日期", value=_safe_date(p.get("end_date"), today))
                    cf_et = st.time_input("預約還車時間", value=_safe_time(p.get("end_time"), time(18, 0)))
                    p_rt = p.get("return_store", "未指定")
                    cf_rt_store = st.selectbox("還車地點（還車店）", STORE_OPTIONS, index=STORE_OPTIONS.index(p_rt) if p_rt in STORE_OPTIONS else 0)

                c1, c2, c3 = st.columns(3)
                with c1: cf_name = st.text_input("租用者姓名", value=str(p.get("customer_name", "")))
                with c2: cf_phone = st.text_input("聯絡電話", value=fix_phone(p.get("phone", "")))
                with c3: cf_rent = st.text_input("租金總額", value=str(p.get("total_rent", "0")))
                cf_notes = st.text_area("備註", value=str(p.get("notes", "")))

                if st.form_submit_button("💾 確認建立訂單（寫入 Google 試算表）", use_container_width=True, type="primary"):
                    s_str = f"{cf_sd.isoformat()} {cf_st.strftime('%H:%M')}"
                    e_str = f"{cf_ed.isoformat()} {cf_et.strftime('%H:%M')}"
                    if e_str <= s_str:
                        st.error("還車時間必須晚於取車時間！")
                    elif has_conflict(bookings, cf_plate, s_str, e_str):
                        st.error("該時段已有其他未結案訂單，請確認是否撞期！")
                    else:
                        new_b = {
                            "booking_id": generate_booking_id(), "vehicle_plate": cf_plate,
                            "start_datetime": protect_text_for_sheet(s_str),
                            "end_datetime": protect_text_for_sheet(e_str),
                            "accessories": "", "status": "已預約",
                            "picked_up": "FALSE", "pickup_datetime": "", "pickup_mileage": "",
                            "pickup_store": "" if cf_pk_store == "未指定" else cf_pk_store,
                            "pickup_staff": "",
                            "returned": "FALSE", "return_datetime": "", "return_mileage": "",
                            "return_store": "" if cf_rt_store == "未指定" else cf_rt_store,
                            "return_staff": "",
                            "customer_id_number": "", "customer_name": cf_name.strip(),
                            "phone": protect_phone_for_sheet(cf_phone),
                            "rent_city": "", "rent_district": "",
                            "location_code": cf_source if cf_source != "門市訂單" else "",
                            "source": cf_source,
                            "platform_order_id": cf_pid.strip(),
                            "total_rent": cf_rent.strip(), "deposit": "0", "balance": cf_rent.strip(),
                            "accessory_value": "", "overtime_fee": "", "fuel_fee": "", "repair_fee": "",
                            "loss_of_use_fee": "", "depreciation_fee": "", "tax_fee": "", "accessory_damage_fee": "",
                            "notes": cf_notes.strip(),
                        }
                        ok, msg = add_booking_to_sheet(new_b)
                        if ok:
                            del st.session_state["ai_parsed_order"]
                            st.success(f"✅ 已成功建立訂單：{cf_plate}（{cf_source}）！")
                            st.rerun()
                        else:
                            st.error(msg)

    with ai_tab2:
        st.caption("直接用中文問我目前系統裡的即時資料，例如：「明天左營有哪些車要出？」「台北現在有幾台九座？」「Klook 訂單有幾筆？」")
        if "ai_chat_history" not in st.session_state:
            st.session_state["ai_chat_history"] = []

        for m in st.session_state["ai_chat_history"]:
            with st.chat_message(m["role"]):
                st.markdown(m["content"])

        user_q = st.chat_input("請輸入問題...")
        if user_q:
            st.session_state["ai_chat_history"].append({"role": "user", "content": user_q})
            with st.chat_message("user"):
                st.markdown(user_q)

            v_summary = [
                f"{v['plate']}({v['model']}/{v.get('branch','總公司')}/{v['status']}/里程{v['mileage']})"
                for v in all_vehicles
            ]
            b_summary = [
                f"{b['vehicle_plate']}|{b['status']}|{b.get('source','門市訂單')}|{b['start_datetime']}~{b['end_datetime']}|借:{b['pickup_store']}|還:{b['return_store']}|客:{b['customer_name']}|租金:{b['total_rent']}|備註:{b['notes']}"
                for b in bookings
                if b["end_datetime"] >= (today - timedelta(days=7)).strftime("%Y-%m-%d")
            ]
            sys_context = (
                f"今天日期：{today.isoformat()}（明天：{(today + timedelta(days=1)).isoformat()}）。\n"
                f"你是一個租車營運系統的專業 AI 助理，請用繁體中文簡潔回答。\n"
                f"【車輛清單（共 {len(all_vehicles)} 台）】\n" + "\n".join(v_summary) + "\n\n"
                f"【近期與未來訂單清單（共 {len(b_summary)} 筆）】\n" + "\n".join(b_summary)
            )
            with st.chat_message("assistant"):
                with st.spinner("思考中..."):
                    try:
                        resp = ai_client.models.generate_content(
                            model=GEMINI_MODEL,
                            contents=f"{sys_context}\n\n使用者問題：{user_q}",
                        )
                        ans = resp.text
                    except Exception as e:
                        ans = f"呼叫 AI 失敗：{e}"
                    st.markdown(ans)
            st.session_state["ai_chat_history"].append({"role": "assistant", "content": ans})

# ==================== 頁面 7：員工管理（僅管理員） ====================
elif is_admin and selected_menu == "🔐 員工管理":
    sf1, sf2, sf3 = st.columns([4, 1, 1])
    with sf1: st.caption("僅管理員可見（啟用中的員工會自動同步至紅單負責專員選單）")
    with sf2:
        if st.button("🔄 重新整理", use_container_width=True, key="refresh_staff"):
            get_staff.clear(); st.rerun()
    with sf3:
        if st.button("➕ 新增員工", use_container_width=True, type="primary"): open_add_staff_dialog()
    for s in all_staff:
        st_badge = "🟢 啟用中" if s["active"] else "⚪ 已停用"
        with st.expander(f"{st_badge} ｜ {s['name']}（{s['username']}）｜ {s['role']} ｜ {s['store'] or '未指定據點'}"):
            with st.form(f"edit_staff_{s['username']}"):
                sc1, sc2 = st.columns(2)
                with sc1:
                    st.text_input("帳號（不可修改）", value=s["username"], disabled=True, key=f"su_{s['username']}")
                    e_spwd = st.text_input("密碼", value=s["password"], key=f"sp_{s['username']}")
                    e_sname = st.text_input("姓名", value=s["name"], key=f"sn_{s['username']}")
                with sc2:
                    e_srole = st.selectbox("權限角色", ROLE_OPTIONS, index=ROLE_OPTIONS.index(s["role"]) if s["role"] in ROLE_OPTIONS else 0, key=f"sr_{s['username']}")
                    e_sstore = st.selectbox("所屬據點", STORE_OPTIONS, index=STORE_OPTIONS.index(s["store"]) if s["store"] in STORE_OPTIONS else 0, key=f"ss_{s['username']}")
                    e_sact = st.checkbox("啟用帳號", value=s["active"], key=f"sa_{s['username']}")
                sb1, sb2 = st.columns(2)
                with sb1: save_s = st.form_submit_button("💾 更新員工帳號", use_container_width=True)
                with sb2: del_s = st.form_submit_button("🗑️ 刪除此帳號", use_container_width=True)
                if save_s:
                    ok, msg = update_staff_in_sheet(s["username"], {
                        "username": s["username"], "password": e_spwd.strip(), "name": e_sname.strip(),
                        "role": e_srole, "store": "" if e_sstore == "未指定" else e_sstore,
                        "active": "TRUE" if e_sact else "FALSE",
                    })
                    if ok: st.success(f"已更新 {e_sname}！"); st.rerun()
                    else: st.error(msg)
                if del_s:
                    if s["username"] == current_user["username"]:
                        st.error("不能刪除自己目前登入中的帳號！")
                    else:
                        ok, msg = delete_staff_from_sheet(s["username"])
                        if ok: st.success(f"已刪除 {s['name']}！"); st.rerun()
                        else: st.error(msg)
