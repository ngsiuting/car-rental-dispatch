from datetime import datetime

# -------------------- Google Sheets API 設定（租車主系統） --------------------
GAS_URL = "https://script.google.com/macros/s/AKfycbyKTgLqL-0c2zaaRSGncwBzYttPWZRNCT4z-MAtHfwUXLazkUH3TqKvHtl1SzcFNaDeuw/exec"

# -------------------- Google AI (Gemini) 設定 --------------------
GEMINI_MODEL = "gemini-3.5-flash-lite"

# -------------------- Google Drive 存檔設定 --------------------
DRIVE_INTERNAL_FOLDER_ID = "1ViT3PtOPL3zYot7fAOwxEBCkTTIvxUOt"  # 租車系統_內部證件
DRIVE_CUSTOMER_FOLDER_ID = "1pY-NpFkdriTd6Aw9tFBRVdNOKvQR4DAg"  # 租車系統_客人交車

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

# -------------------- 常用小工具函式 --------------------
def get_default_branch_for_user(user):
    if user.get("role") == "管理員":
        return "全部分區"
    store = str(user.get("store", "")).strip()
    if store in ("板橋", "台北車站", "桃園機場"):
        return "台北"
    if store in ("左營", "高雄", "小港", "燕巢"):
        return "左營"
    return "全部分區"

def get_booking_bar_colors(b):
    status = b.get("status", "已預約")
    if status == "已預約":
        stores = {b.get("pickup_store", ""), b.get("return_store", "")}
        if "桃園機場" in stores:
            return "#f472b6", "#111827"
        if "小港" in stores or "台北車站" in stores:
            return "#eab308", "#111827"
        if "左營" in stores or "板橋" in stores:
            return "#22c55e", "#ffffff"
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

def fix_phone(val):
    s = str(val).strip()
    if s.startswith("'"):
        s = s[1:]
    if s.isdigit() and len(s) == 9 and s.startswith("9"):
        return "0" + s
    return s

def protect_text_for_sheet(val):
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

def generate_booking_id():
    return f"B{datetime.now().strftime('%Y%m%d%H%M%S')}"