import json
from datetime import datetime, time, timedelta
import streamlit as st
from google.genai import types

from config import (
    GEMINI_MODEL,
    VEHICLE_STATUS_OPTIONS,
    VEHICLE_BRANCH_OPTIONS,
    BRANCH_FILTER_OPTIONS,
    SEAT_OPTIONS,
    STORE_OPTIONS,
    ROLE_OPTIONS,
    SOURCE_OPTIONS,
    COMPANY_MAP,
    COMPANY_NAMES,
    TAIWAN_DISTRICTS,
    CITY_LIST,
    TICKET_STAFF_LIST as DEFAULT_TICKET_STAFF_LIST,
    get_default_branch_for_user,
    get_booking_bar_colors,
    format_company_option,
    fix_phone,
    protect_text_for_sheet,
    protect_phone_for_sheet,
    to_float,
    format_customer_option,
    parse_dt_safe,
    compute_booking_status,
    generate_booking_id,
)
from api_sheets import (
    get_gemini_client,
    get_staff,
    add_staff_to_sheet,
    update_staff_in_sheet,
    delete_staff_from_sheet,
    get_vehicles,
    add_vehicle_to_sheet,
    update_vehicle_in_sheet,
    delete_vehicle_from_sheet,
    get_customers,
    add_customer_to_sheet,
    update_customer_in_sheet,
    delete_customer_from_sheet,
    get_bookings,
    has_conflict,
    add_booking_to_sheet,
    update_booking_in_sheet,
    delete_booking_from_sheet,
)
from handover import render_handover_panel
from tickets import render_tickets_page

st.set_page_config(page_title="租車排車單 & 罰單轉責系統", layout="wide")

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

# -------------------- 彈出視窗元件 --------------------
@st.dialog("➕ 新增訂單 / 預約")
def open_add_booking_dialog(active_vehicles, all_customers, all_bookings, default_start_date):
    if not active_vehicles:
        st.warning("目前沒有「可排車」的車輛，請先聯繫管理員新增車輛！")
        return
    st.markdown("##### 1. 車輛、來源與預約明細")
    s1, s2 = st.columns(2)
    with s1: f_source = st.selectbox("訂單來源 *", SOURCE_OPTIONS, key="nb_source")
    with s2: f_platform_id = st.text_input("平台訂單編號", placeholder="非門市訂單建議填寫" if f_source != "門市訂單" else "門市訂單可免填", key="nb_platform_id")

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
    with st1: f_pk_store = st.selectbox("取車地點（借出店）", STORE_OPTIONS, key="nb_pk_store")
    with st2: f_rt_store = st.selectbox("還車地點（還車店）", STORE_OPTIONS, key="nb_rt_store")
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
        f_loc_code = st.text_input("排車表短標籤（留空自動帶入來源）", placeholder=f_source if f_source != "門市訂單" else (f_pk_store if f_pk_store != "未指定" else "如 左營"), key="nb_loc_code")

    l1, l2 = st.columns(2)
    with l1: f_city = st.selectbox("租用地點（縣市）", CITY_LIST, index=CITY_LIST.index(d_city), key=f"nb_ct_{sel_cust}")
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
                "pickup_store": "" if f_pk_store == "未指定" else f_pk_store, "pickup_staff": "",
                "returned": "FALSE", "return_datetime": "", "return_mileage": "",
                "return_store": "" if f_rt_store == "未指定" else f_rt_store, "return_staff": "",
                "customer_id_number": f_cid.strip().upper(), "customer_name": f_name.strip(),
                "phone": protect_phone_for_sheet(f_phone),
                "rent_city": "" if f_city == "未指定" else f_city, "rent_district": "" if f_dist == "未指定" else f_dist,
                "location_code": final_loc_code, "source": f_source, "platform_order_id": f_platform_id.strip(),
                "total_rent": f_rent.strip(), "deposit": f_dep.strip(),
                "balance": str(int(bal_val)) if bal_val.is_integer() else str(bal_val),
                "accessory_value": "", "overtime_fee": "", "fuel_fee": "", "repair_fee": "",
                "loss_of_use_fee": "", "depreciation_fee": "", "tax_fee": "", "accessory_damage_fee": "",
                "notes": f_notes.strip(),
            }
            ok, msg = add_booking_to_sheet(new_b)
            if ok: st.success("已建立預約訂單！"); st.rerun()
            else: st.error(msg)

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
                    "model": v_model.strip(), "plate": v_plate.strip(), "branch": v_branch,
                    "company": "" if v_company == "未指定" else v_company, "tax_id": COMPANY_MAP.get(v_company, ""),
                    "seats": v_seats, "color": v_color.strip(), "year": v_year.strip(),
                    "mileage": v_mileage.strip(), "last_service_mileage": v_last_srv.strip(),
                    "insurance_due": v_ins_due.strip(), "inspection_due": v_insp_due.strip(),
                    "inspection_mileage": v_insp_mil.strip(), "status": v_status, "notes": v_notes.strip(),
                })
                if ok: st.success(f"已新增 {v_plate}（{v_branch}）！"); st.rerun()
                else: st.error(msg)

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
            if ok: st.success(f"已新增客戶 {c_name}！"); st.rerun()
            else: st.error(msg)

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
                if ok: st.success(f"已新增員工 {s_name}！"); st.rerun()
                else: st.error(msg)

# -------------------- 介面顯示與編輯元件 --------------------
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

def render_booking_editor(b, active_vehicles, all_customers, all_bookings, key_prefix="edit"):
    bid = b["booking_id"]
    plate_options = [v["plate"] for v in active_vehicles]
    if b["vehicle_plate"] not in plate_options:
        plate_options.append(b["vehicle_plate"])
    s_dt_obj = parse_dt_safe(b["start_datetime"]) or datetime.now()
    e_dt_obj = parse_dt_safe(b["end_datetime"]) or datetime.now()

    with st.container(border=True):
        if st.button("📱 進入交車（4 步驟全螢幕流程）", key=f"go_ho_{key_prefix}_{bid}", type="primary", use_container_width=True):
            st.session_state["active_handover_bid"] = bid
            st.rerun()
        st.markdown("#### 🚗 車輛、來源與產品明細")
        s1, s2 = st.columns(2)
        cur_src = b.get("source", "門市訂單")
        src_idx = SOURCE_OPTIONS.index(cur_src) if cur_src in SOURCE_OPTIONS else 0
        with s1: e_source = st.selectbox("訂單來源", SOURCE_OPTIONS, index=src_idx, key=f"{key_prefix}_src_{bid}")
        with s2: e_platform_id = st.text_input("平台訂單編號", value=b.get("platform_order_id", ""), key=f"{key_prefix}_pid_{bid}")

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

            # 手動新增 / 更新至客戶資料庫按鈕
            if st.button("👤 新增 / 更新至客戶資料庫", use_container_width=True, key=f"{key_prefix}_sync_cust_btn_{bid}"):
                clean_id = e_cid.strip().upper()
                clean_name = e_name.strip()
                if not clean_id or not clean_name:
                    st.warning("請先填寫「租用者姓名」與「身分證字號」，再加入客戶資料庫！")
                else:
                    c_payload = {
                        "id_number": clean_id,
                        "name": clean_name,
                        "city": "" if e_city == "未指定" else e_city,
                        "district": "" if e_dist == "未指定" else e_dist,
                        "address": "",
                        "phone": protect_phone_for_sheet(e_phone),
                        "phone2": "",
                        "fax": "",
                        "email": "",
                        "notes": "",
                    }
                    existing = any(c["id_number"] == clean_id for c in all_customers)
                    if existing:
                        ok_c, msg_c = update_customer_in_sheet(clean_id, c_payload)
                        if ok_c:
                            get_customers.clear()
                            st.success(f"✅ 已更新既有客戶：**{clean_name}**（`{clean_id}`）！")
                        else:
                            st.error(f"更新客戶失敗：{msg_c}")
                    else:
                        ok_c, msg_c = add_customer_to_sheet(c_payload)
                        if ok_c:
                            get_customers.clear()
                            st.success(f"✅ 已新增至客戶資料庫：**{clean_name}**（`{clean_id}`）！")
                        else:
                            st.error(f"新增客戶失敗：{msg_c}")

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
                    "start_datetime": protect_text_for_sheet(s_str), "end_datetime": protect_text_for_sheet(e_str),
                    "accessories": e_acc.strip(), "status": new_status,
                    "picked_up": "TRUE" if e_picked else "FALSE", "pickup_datetime": protect_text_for_sheet(e_pk_dt),
                    "pickup_mileage": e_pk_mil.strip(), "pickup_store": "" if e_pk_store == "未指定" else e_pk_store,
                    "pickup_staff": e_pk_staff.strip(),
                    "returned": "TRUE" if e_ret else "FALSE", "return_datetime": protect_text_for_sheet(e_rt_dt),
                    "return_mileage": e_rt_mil.strip(), "return_store": "" if e_rt_store == "未指定" else e_rt_store,
                    "return_staff": e_rt_staff.strip(),
                    "customer_id_number": e_cid.strip().upper(), "customer_name": e_name.strip(),
                    "phone": protect_phone_for_sheet(e_phone),
                    "rent_city": "" if e_city == "未指定" else e_city, "rent_district": "" if e_dist == "未指定" else e_dist,
                    "location_code": e_loc_code.strip(), "source": e_source, "platform_order_id": e_platform_id.strip(),
                    "total_rent": e_rent.strip(), "deposit": e_dep.strip(), "balance": bal_str,
                    "accessory_value": e_acc_val.strip(), "overtime_fee": e_ovt.strip(), "fuel_fee": e_fuel.strip(),
                    "repair_fee": e_rep.strip(), "loss_of_use_fee": e_loss.strip(), "depreciation_fee": e_depr.strip(),
                    "tax_fee": e_tax.strip(), "accessory_damage_fee": e_admg.strip(), "notes": e_notes.strip(),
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
                            if v_ok: msg_extra = f"（已同步將 {e_plate} 最新里程更新為 {e_rt_mil.strip()} KM）"
                    st.success(f"已更新訂單 {bid}（狀態：{new_status}）！{msg_extra}")
                    st.rerun()
                else:
                    st.error(msg)
        if del_clicked and is_admin:
            ok, msg = delete_booking_from_sheet(bid)
            if ok:
                if "booking_id" in st.query_params: del st.query_params["booking_id"]
                st.success("已刪除訂單！"); st.rerun()
            else:
                st.error(msg)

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
                "model": e_model.strip(), "plate": plate, "branch": e_branch,
                "company": "" if e_company == "未指定" else e_company, "tax_id": COMPANY_MAP.get(e_company, ""),
                "seats": e_seats, "color": e_color.strip(), "year": e_year.strip(),
                "mileage": e_mileage.strip(), "last_service_mileage": e_last_srv.strip(),
                "insurance_due": e_ins_due.strip(), "inspection_due": e_insp_due.strip(),
                "inspection_mileage": e_insp_mil.strip(), "status": e_status, "notes": e_notes.strip(),
            })
            if ok: st.success(f"已更新 {plate}（{e_branch}）！"); st.rerun()
            else: st.error(msg)
        if del_v:
            ok, msg = delete_vehicle_from_sheet(plate)
            if ok:
                if "plate" in st.query_params: del st.query_params["plate"]
                st.success(f"已刪除 {plate}！"); st.rerun()
            else: st.error(msg)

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
        if ok: st.success(f"已更新 {e_name}！"); st.rerun()
        else: st.error(msg)
    if del_c and is_admin:
        ok, msg = delete_customer_from_sheet(id_num)
        if ok: st.success(f"已刪除 {c['name']}！"); st.rerun()
        else: st.error(msg)

# -------------------- 讀取主系統資料 --------------------
all_vehicles = get_vehicles()
active_vehicles = [v for v in all_vehicles if v["status"] != "停用報廢"]
all_customers = get_customers()
bookings = get_bookings()
all_staff = get_staff()
active_staff_names = [s["name"] for s in all_staff if s["active"]]
ticket_staff_list = active_staff_names if active_staff_names else DEFAULT_TICKET_STAFF_LIST
today = (datetime.utcnow() + timedelta(hours=8)).date()

# -------------------- 全螢幕專注交車模式 --------------------
if st.session_state.get("active_handover_bid"):
    target_bid = st.session_state["active_handover_bid"]
    target_booking = next((x for x in bookings if x["booking_id"] == target_bid), None)

    if st.button("← 返回訂單列表", type="secondary"):
        st.session_state.pop("active_handover_bid", None)
        st.rerun()

    if target_booking:
        render_handover_panel(target_booking, key_prefix="focus_ho")
    else:
        st.warning("找不到該筆訂單，可能已被刪除。")
    st.stop()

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
    with col_date: start_date = st.date_input("開始日期（往後顯示 30 天）", value=today)
    with col_range:
        end_date = start_date + timedelta(days=NUM_DAYS - 1)
        st.write(""); st.write("")
        st.caption(f"📅 區間：**{start_date.strftime('%Y/%m/%d')}** ～ **{end_date.strftime('%Y/%m/%d')}**")
    with col_branch: selected_branch = st.selectbox("所屬分區", BRANCH_FILTER_OPTIONS, index=default_branch_idx, key="top_branch_filter")
    branch_active_vehicles = (
        active_vehicles if selected_branch == "全部分區"
        else [v for v in active_vehicles if v.get("branch", "總公司") == selected_branch]
    )
    models = ["全部車款"] + sorted(list(set(v["model"] for v in branch_active_vehicles)))
    with col_filter: selected_model = st.selectbox("篩選車款", models)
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
        home_branch = st.radio("檢視分區", BRANCH_FILTER_OPTIONS, index=default_branch_idx, horizontal=True, label_visibility="collapsed", key="home_branch_radio")

    def _is_date_match(dt_str, target_date):
        d = parse_dt_safe(dt_str)
        return d is not None and d.date() == target_date

    home_vehicles = all_vehicles if home_branch == "全部分區" else [v for v in all_vehicles if v.get("branch", "總公司") == home_branch]
    home_plate_set = {v["plate"] for v in home_vehicles}
    schedulable_plates = {v["plate"] for v in home_vehicles if v["status"] == "可排車"}
    rented_plates = {b["vehicle_plate"] for b in bookings if b["status"] == "出租中" and b["vehicle_plate"] in schedulable_plates}
    maint_plates = {b["vehicle_plate"] for b in bookings if b["status"] == "維修中" and b["vehicle_plate"] in schedulable_plates and b["vehicle_plate"] not in rented_plates}
    in_stock_plates = sorted(list(schedulable_plates - rented_plates - maint_plates))

    today_pickups = [b for b in bookings if _is_date_match(b["start_datetime"], today) and b["status"] != "維修中" and b["vehicle_plate"] in home_plate_set]
    today_returns = [b for b in bookings if _is_date_match(b["end_datetime"], today) and b["status"] != "維修中" and b["vehicle_plate"] in home_plate_set]
    tmr_pickups = [b for b in bookings if _is_date_match(b["start_datetime"], tomorrow) and b["status"] != "維修中" and b["vehicle_plate"] in home_plate_set]
    tmr_returns = [b for b in bookings if _is_date_match(b["end_datetime"], tomorrow) and b["status"] != "維修中" and b["vehicle_plate"] in home_plate_set]

    k0, k1, k2, k3, k4 = st.columns(5)
    k0.metric(f"🏢 {home_branch}在庫車輛", f"{len(in_stock_plates)} 台")
    k0.caption(f"可排 {len(schedulable_plates)} - 出租 {len(rented_plates)} - 維修 {len(maint_plates)}")
    k1.metric(f"📤 今日出車 ({today.strftime('%m/%d')})", f"{len(today_pickups)} 台")
    k2.metric(f"📥 今日還車 ({today.strftime('%m/%d')})", f"{len(today_returns)} 台")
    k3.metric(f"📤 明日出車 ({tomorrow.strftime('%m/%d')})", f"{len(tmr_pickups)} 台")
    k4.metric(f"📥 明日還車 ({tomorrow.strftime('%m/%d')})", f"{len(tmr_returns)} 台")

    with st.expander(f"🚘 查看「{home_branch}」目前在庫可調度車號（共 {len(in_stock_plates)} 台）", expanded=False):
        if not in_stock_plates: st.warning("目前沒有在庫車輛，所有可排車輛皆在出租中或維修中！")
        else: st.write("、".join([f"`{p}`" for p in in_stock_plates]))

    st.divider()
    if pending_orders:
        st.warning(f"🔔 目前有 **{len(pending_orders)}** 筆「待確認訂單」（尚未指派車號），請盡快確認並派車！")
        for b in pending_orders:
            src_lbl = b.get("source", "其他")
            pid_lbl = f" ({b['platform_order_id']})" if b.get("platform_order_id") else ""
            store_str = f"{b['pickup_store'] or '未指定'} → {b['return_store'] or '未指定'}"
            card_title = f"🆕 【{src_lbl}{pid_lbl}】 {b['start_datetime']} ~ {b['end_datetime']} ｜ {b['customer_name'] or '-'} ｜ {store_str} ｜ 📞 {b['phone'] or '-'}"
            with st.expander(card_title, expanded=True):
                render_booking_editor(b, active_vehicles, all_customers, bookings, key_prefix="home_pending")
        st.divider()

    def _toggle_prepared(b, checked):
        raw_notes = str(b.get("notes", "") or "")
        tag = "【已整理】"
        new_notes = (raw_notes if tag in raw_notes else f"{tag} {raw_notes}".strip()) if checked else raw_notes.replace(tag, "").strip()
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
            t_str = b[time_field][11:16] if len(b[time_field]) >= 16 else b[time_field]
            store_str = b[store_field] or "未指定店點"
            src_str = b.get("source", "門市訂單")
            pid_str = f" ({b['platform_order_id']})" if b.get("platform_order_id") else ""
            is_prepared = "【已整理】" in str(b.get("notes", ""))
            prep_badge = " ✅ 已整理" if (show_prepare_check and is_prepared) else (" ⬜ 未整理" if show_prepare_check else "")
            label = f"{icon} **{t_str}** ｜ 車號：`{b['vehicle_plate']}`{prep_badge} ｜ 【{src_str}{pid_str}】｜ {b['customer_name'] or '-'} ｜ {store_str} ｜ 📞 {b['phone'] or '-'}"
            if show_prepare_check:
                chk_col, exp_col = st.columns([0.18, 0.82])
                with chk_col:
                    st.write("")
                    new_chk = st.checkbox("已整理", value=is_prepared, key=f"{key_tag}_prep_{b['booking_id']}")
                    if new_chk != is_prepared: _toggle_prepared(b, new_chk)
                with exp_col:
                    with st.expander(label): render_booking_editor(b, active_vehicles, all_customers, bookings, key_prefix=key_tag)
            else:
                with st.expander(label): render_booking_editor(b, active_vehicles, all_customers, bookings, key_prefix=key_tag)

    col_t1, col_t2 = st.columns(2)
    with col_t1: _render_daily_list(f"📤 今天要出車（{today.strftime('%Y/%m/%d')}）", today_pickups, "start_datetime", "pickup_store", "home_tp")
    with col_t2: _render_daily_list(f"📥 今天要還車（{today.strftime('%Y/%m/%d')}）", today_returns, "end_datetime", "return_store", "home_tr")
    st.divider()
    col_m1, col_m2 = st.columns(2)
    with col_m1: _render_daily_list(f"📤 明天要出車（{tomorrow.strftime('%Y/%m/%d')}）", tmr_pickups, "start_datetime", "pickup_store", "home_mp", show_prepare_check=True)
    with col_m2: _render_daily_list(f"📥 明天要還車（{tomorrow.strftime('%Y/%m/%d')}）", tmr_returns, "end_datetime", "return_store", "home_mr")

# ==================== 頁面 0.5：待確認訂單 ====================
elif selected_menu == pending_label:
    pc1, pc2 = st.columns([4, 1])
    with pc1: st.caption("顯示所有由 Gmail 自動抓入或尚未指派車號（車號為「待派車」或空白）的訂單")
    with pc2:
        if st.button("🔄 重新整理", use_container_width=True, key="refresh_pending"): get_bookings.clear(); st.rerun()
    if not pending_orders: st.success("✅ 太棒了！目前沒有任何待確認訂單。")
    else:
        st.info(f"目前共有 **{len(pending_orders)}** 筆待確認訂單，請選好車號後按「儲存更新至 Google 試算表」。")
        for b in pending_orders:
            src_lbl = b.get("source", "其他")
            pid_lbl = f" ({b['platform_order_id']})" if b.get("platform_order_id") else ""
            store_str = f"{b['pickup_store'] or '未指定'} → {b['return_store'] or '未指定'}"
            with st.expander(f"🆕 【{src_lbl}{pid_lbl}】 {b['start_datetime']} ~ {b['end_datetime']} ｜ {b['customer_name'] or '-'} ｜ {store_str} ｜ 📞 {b['phone'] or '-'}", expanded=True):
                render_booking_editor(b, active_vehicles, all_customers, bookings, key_prefix="page_pending")

# ==================== 頁面 1：30天排車單 ====================
elif selected_menu == "📅 30天排車單":
    if not vehicles: st.info(f"「{selected_branch}」目前沒有符合篩選條件的可排車輛。")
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
            html += f'<th class="{"weekend" if d_obj.weekday() >= 5 else ""}">{weekday_map[d_obj.weekday()]}</th>'
        html += "</tr><tr>"
        for idx, d_obj in enumerate(date_list):
            lbl = f"{d_obj.month}/{d_obj.day}" if (idx == 0 or d_obj.day == 1) else f"{d_obj.day}"
            html += f'<th class="{"weekend" if d_obj.weekday() >= 5 else ""}" style="font-size:11px;">{lbl}</th>'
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
                    if st.button("✖️ 關閉車輛資訊", use_container_width=True): del st.query_params["plate"]; st.rerun()
                render_vehicle_readonly(selected_v)

        selected_bid = st.query_params.get("booking_id")
        if selected_bid:
            selected_b = next((b for b in bookings if b["booking_id"] == selected_bid), None)
            if selected_b:
                st.divider()
                bc1, bc2 = st.columns([4, 1])
                with bc1: st.subheader(f"🔎 訂單管理：【{selected_b['status']}】{selected_b['vehicle_plate']} ｜ {selected_b['customer_name'] or '-'}")
                with bc2:
                    if st.button("✖️ 關閉訂單", use_container_width=True): del st.query_params["booking_id"]; st.rerun()
                render_booking_editor(selected_b, active_vehicles, all_customers, bookings, key_prefix="clicked")

# ==================== 頁面 2：區間訂單明細 ====================
elif selected_menu == "📋 區間訂單明細":
    lc1, lc2 = st.columns([4, 1])
    with lc1: st.caption(f"分區：{selected_branch} ｜ 區間：{start_date.strftime('%Y/%m/%d')} ～ {end_date.strftime('%Y/%m/%d')}")
    with lc2:
        if st.button("🔄 重新整理訂單", use_container_width=True, key="refresh_bookings"): get_bookings.clear(); st.rerun()
    filtered_plate_set = {v["plate"] for v in vehicles}
    window_bookings = [
        b for b in bookings
        if parse_dt_safe(b["end_datetime"]) > window_start_dt and parse_dt_safe(b["start_datetime"]) < window_end_dt
        and b["vehicle_plate"] in filtered_plate_set
    ]
    if not window_bookings: st.info("這個區間與分區內目前還沒有排車紀錄。")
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
        with vh2: vm_branch = st.selectbox("篩選分區", BRANCH_FILTER_OPTIONS, index=0, label_visibility="collapsed", key="vm_branch_sel")
        with vh3:
            if st.button("🔄 重新整理", use_container_width=True, key="refresh_vehicles"): get_vehicles.clear(); st.rerun()
        with vh4:
            if st.button("➕ 新增車輛", use_container_width=True, type="primary"): open_add_vehicle_dialog()
    else:
        vh1, vh2, vh3 = st.columns([3.5, 1.5, 1])
        with vh1: st.caption("一般員工僅供查看")
        with vh2: vm_branch = st.selectbox("篩選分區", BRANCH_FILTER_OPTIONS, index=default_branch_idx, label_visibility="collapsed", key="vm_branch_ro")
        with vh3:
            if st.button("🔄 重新整理", use_container_width=True, key="refresh_vehicles_ro"): get_vehicles.clear(); st.rerun()

    display_vehicles = all_vehicles if vm_branch == "全部分區" else [v for v in all_vehicles if v.get("branch", "總公司") == vm_branch]
    st.caption(f"目前顯示 **{len(display_vehicles)}** 台車輛（分區：{vm_branch}）")
    for v in display_vehicles:
        badge = "🟢" if v["status"] == "可排車" else ("🟡" if v["status"] == "長租中" else "⚪")
        comp = f"{v['company']}（{v['tax_id']}）" if v["company"] else "未指定公司"
        with st.expander(f"{badge} 【{v.get('branch', '總公司')}｜{v['status']}】{v['model']} ｜ {v['plate']} ｜ {comp} ｜ 里程：{v['mileage'] or '-'}"):
            if is_admin: render_vehicle_editor(v, key_prefix="vedit")
            else: render_vehicle_readonly(v)

# ==================== 頁面 4：客戶管理 ====================
elif selected_menu == "👥 客戶管理":
    cu1, cu2, cu3 = st.columns([4, 1, 1])
    with cu1: st.caption("即時連動 Google 試算表 `customers`")
    with cu2:
        if st.button("🔄 重新整理", use_container_width=True, key="refresh_customers"): get_customers.clear(); st.rerun()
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

# ==================== 頁面 5：罰單轉責管理 ====================
elif selected_menu == "🚨 罰單轉責管理":
    render_tickets_page(staff_name, all_customers, ticket_staff_list)

# ==================== 頁面 6：AI 助手 ====================
elif selected_menu == "🤖 AI 助手":
    ai_client = get_gemini_client()
    if not ai_client:
        st.warning("⚠️ 尚未設定 `GEMINI_API_KEY`！")
        st.stop()

    ai_tab1, ai_tab2 = st.tabs(["📸 截圖一鍵建單", "💬 即時查車與營運問答"])
    with ai_tab1:
        uploaded_img = st.file_uploader("上傳訂單截圖", type=["png", "jpg", "jpeg", "webp"], key="ai_order_img")
        if uploaded_img:
            st.image(uploaded_img, width=360, caption="已上傳的截圖")
            if st.button("🤖 AI 自動辨識訂單欄位", type="primary", key="ai_parse_btn"):
                with st.spinner("Gemini AI 辨識中..."):
                    try:
                        img_bytes = uploaded_img.getvalue()
                        mime_type = uploaded_img.type or "image/jpeg"
                        prompt = (
                            "你是台灣租車系統助手。請辨識截圖並只回傳 JSON：\n"
                            '{"source":"門市訂單/Klook/Trip/Gogoout/KKday/固得/其他","platform_order_id":"","customer_name":"","phone":"","start_date":"YYYY-MM-DD","start_time":"HH:MM","end_date":"YYYY-MM-DD","end_time":"HH:MM","pickup_store":"未指定/左營/高雄/小港/燕巢/板橋/台北車站/桃園機場","return_store":"未指定/左營/高雄/小港/燕巢/板橋/台北車站/桃園機場","total_rent":"0","notes":""}'
                        )
                        resp = ai_client.models.generate_content(
                            model=GEMINI_MODEL,
                            contents=[types.Part.from_bytes(data=img_bytes, mime_type=mime_type), prompt],
                            config=types.GenerateContentConfig(response_mime_type="application/json"),
                        )
                        st.session_state["ai_parsed_order"] = json.loads(resp.text)
                        st.success("✅ AI 辨識完成！")
                    except Exception as e:
                        st.error(f"AI 辨識失敗：{e}")

        if "ai_parsed_order" in st.session_state:
            p = st.session_state["ai_parsed_order"]
            with st.form("ai_confirm_booking_form"):
                a1, a2, a3 = st.columns(3)
                p_src = p.get("source", "其他") if p.get("source") in SOURCE_OPTIONS else "其他"
                with a1: cf_source = st.selectbox("訂單來源", SOURCE_OPTIONS, index=SOURCE_OPTIONS.index(p_src))
                with a2: cf_pid = st.text_input("平台訂單編號", value=str(p.get("platform_order_id", "")))
                with a3: cf_plate = st.selectbox("指派車號 *", [v["plate"] for v in active_vehicles])

                def _sd(v, fb):
                    try: return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
                    except Exception: return fb
                def _st(v, fb):
                    try: return datetime.strptime(str(v)[:5], "%H:%M").time()
                    except Exception: return fb

                b1, b2 = st.columns(2)
                with b1:
                    cf_sd = st.date_input("預約取車日期", value=_sd(p.get("start_date"), today))
                    cf_st = st.time_input("預約取車時間", value=_st(p.get("start_time"), time(9, 0)))
                    cf_pk_store = st.selectbox("取車地點", STORE_OPTIONS, index=STORE_OPTIONS.index(p.get("pickup_store")) if p.get("pickup_store") in STORE_OPTIONS else 0)
                with b2:
                    cf_ed = st.date_input("預約還車日期", value=_sd(p.get("end_date"), today))
                    cf_et = st.time_input("預約還車時間", value=_st(p.get("end_time"), time(18, 0)))
                    cf_rt_store = st.selectbox("還車地點", STORE_OPTIONS, index=STORE_OPTIONS.index(p.get("return_store")) if p.get("return_store") in STORE_OPTIONS else 0)

                c1, c2, c3 = st.columns(3)
                with c1: cf_name = st.text_input("租用者姓名", value=str(p.get("customer_name", "")))
                with c2: cf_phone = st.text_input("聯絡電話", value=fix_phone(p.get("phone", "")))
                with c3: cf_rent = st.text_input("租金總額", value=str(p.get("total_rent", "0")))
                cf_notes = st.text_area("備註", value=str(p.get("notes", "")))

                if st.form_submit_button("💾 確認建立訂單", use_container_width=True, type="primary"):
                    s_str = f"{cf_sd.isoformat()} {cf_st.strftime('%H:%M')}"
                    e_str = f"{cf_ed.isoformat()} {cf_et.strftime('%H:%M')}"
                    if e_str <= s_str: st.error("還車時間必須晚於取車時間！")
                    elif has_conflict(bookings, cf_plate, s_str, e_str): st.error("該時段已撞期！")
                    else:
                        new_b = {
                            "booking_id": generate_booking_id(), "vehicle_plate": cf_plate,
                            "start_datetime": protect_text_for_sheet(s_str), "end_datetime": protect_text_for_sheet(e_str),
                            "accessories": "", "status": "已預約", "picked_up": "FALSE", "pickup_datetime": "",
                            "pickup_mileage": "", "pickup_store": "" if cf_pk_store == "未指定" else cf_pk_store,
                            "pickup_staff": "", "returned": "FALSE", "return_datetime": "", "return_mileage": "",
                            "return_store": "" if cf_rt_store == "未指定" else cf_rt_store, "return_staff": "",
                            "customer_id_number": "", "customer_name": cf_name.strip(),
                            "phone": protect_phone_for_sheet(cf_phone), "rent_city": "", "rent_district": "",
                            "location_code": cf_source if cf_source != "門市訂單" else "", "source": cf_source,
                            "platform_order_id": cf_pid.strip(), "total_rent": cf_rent.strip(), "deposit": "0",
                            "balance": cf_rent.strip(), "accessory_value": "", "overtime_fee": "", "fuel_fee": "",
                            "repair_fee": "", "loss_of_use_fee": "", "depreciation_fee": "", "tax_fee": "",
                            "accessory_damage_fee": "", "notes": cf_notes.strip(),
                        }
                        ok, msg = add_booking_to_sheet(new_b)
                        if ok: del st.session_state["ai_parsed_order"]; st.success(f"✅ 已建立：{cf_plate}！"); st.rerun()
                        else: st.error(msg)

    with ai_tab2:
        if "ai_chat_history" not in st.session_state: st.session_state["ai_chat_history"] = []
        for m in st.session_state["ai_chat_history"]:
            with st.chat_message(m["role"]): st.markdown(m["content"])
        user_q = st.chat_input("請輸入問題...")
        if user_q:
            st.session_state["ai_chat_history"].append({"role": "user", "content": user_q})
            with st.chat_message("user"): st.markdown(user_q)
            v_sum = [f"{v['plate']}({v['model']}/{v.get('branch','總公司')}/{v['status']})" for v in all_vehicles]
            b_sum = [f"{b['vehicle_plate']}|{b['status']}|{b['start_datetime']}~{b['end_datetime']}|{b['customer_name']}" for b in bookings if b["end_datetime"] >= (today - timedelta(days=7)).strftime("%Y-%m-%d")]
            sys_ctx = f"今天：{today.isoformat()}。車輛：{';'.join(v_sum)}。訂單：{';'.join(b_sum)}"
            with st.chat_message("assistant"):
                try: ans = ai_client.models.generate_content(model=GEMINI_MODEL, contents=f"{sys_ctx}\n問題：{user_q}").text
                except Exception as e: ans = f"呼叫 AI 失敗：{e}"
                st.markdown(ans)
            st.session_state["ai_chat_history"].append({"role": "assistant", "content": ans})

# ==================== 頁面 7：員工管理 ====================
elif is_admin and selected_menu == "🔐 員工管理":
    sf1, sf2, sf3 = st.columns([4, 1, 1])
    with sf1: st.caption("僅管理員可見（啟用中的員工會自動同步至紅單負責專員選單）")
    with sf2:
        if st.button("🔄 重新整理", use_container_width=True, key="refresh_staff"): get_staff.clear(); st.rerun()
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
                    if s["username"] == current_user["username"]: st.error("不能刪除自己目前登入中的帳號！")
                    else:
                        ok, msg = delete_staff_from_sheet(s["username"])
                        if ok: st.success(f"已刪除 {s['name']}！"); st.rerun()
                        else: st.error(msg)
