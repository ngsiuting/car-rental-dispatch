import os
import base64
from datetime import datetime
import requests
import streamlit as st
from google import genai
from config import (
    GAS_URL,
    VEHICLE_BRANCH_OPTIONS,
    fix_phone,
    to_bool,
    parse_dt_safe,
    compute_booking_status,
)

def get_gemini_client():
    api_key = ""
    if "GEMINI_API_KEY" in st.secrets:
        api_key = str(st.secrets["GEMINI_API_KEY"]).strip()
    elif os.getenv("GEMINI_API_KEY"):
        api_key = os.getenv("GEMINI_API_KEY").strip()
    if not api_key:
        return None
    return genai.Client(api_key=api_key)

def upload_bytes_to_drive(file_bytes, filename, mime_type, parent_folder_id):
    """透過 Google Apps Script 上傳檔案至 Google Drive（使用本人帳號容量）"""
    payload = {
        "action": "upload_drive",
        "folder_id": parent_folder_id,
        "filename": filename,
        "mime_type": mime_type or "image/jpeg",
        "file_base64": base64.b64encode(file_bytes).decode("utf-8"),
    }
    resp = requests.post(GAS_URL, json=payload, timeout=30)
    if resp.status_code != 200:
        raise Exception(f"GAS HTTP 錯誤：{resp.status_code}")
    result = resp.json()
    if result.get("status") != "ok":
        raise Exception(result.get("message", "GAS 上傳失敗"))
    return result.get("file_id"), result.get("url")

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

# -------------------- staff --------------------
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

# -------------------- vehicles --------------------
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

# -------------------- customers --------------------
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

# -------------------- bookings --------------------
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