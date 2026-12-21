import os
from datetime import datetime, timedelta
import pandas as pd
import gspread
import streamlit as st
from docxtpl import DocxTemplate
from google.oauth2.service_account import Credentials
from config import (
    TICKET_SHEET_NAME,
    BRANCH_LIST,
    RED_TICKET_OPTS,
    TICKET_STATUS_OPTS,
    TRANSFER_OPTS,
    PAYMENT_METHODS,
    match_company_tax_id,
    format_customer_option,
)

@st.cache_resource
def get_ticket_sheet():
    scopes = [
        "[https://www.googleapis.com/auth/spreadsheets](https://www.googleapis.com/auth/spreadsheets)",
        "[https://www.googleapis.com/auth/drive](https://www.googleapis.com/auth/drive)",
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

def render_tickets_page(staff_name, all_customers, ticket_staff_list):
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
        return

    if t_df.empty:
        st.info("目前紅單試算表尚無罰單資料。")
        return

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
                    def_idx = ticket_staff_list.index(staff_name) if staff_name in ticket_staff_list else 0
                    sel_staff = st.selectbox("左營取單人員", ticket_staff_list, index=def_idx, key=f"claim_staff_{r}")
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
            render_ticket_card(row, t_sheet, "zy", all_customers, ticket_staff_list)

    with t3:
        banqiao_df = t_df[
            (t_df["負責專員"] != "")
            & (t_df["目前進度"] != "已處理")
            & ((t_df["目前進度"].isin(["已寄出板橋", "板橋已收到紅單"])) | ((t_df["來源分店"] == "板橋門市") & (t_df["目前進度"] != "待左營寄出")))
        ]
        st.write(f"目前共有 **{len(banqiao_df)}** 張板橋處理中案件")
        for _, row in banqiao_df.iterrows():
            render_ticket_card(row, t_sheet, "bq", all_customers, ticket_staff_list)

    with t4:
        done_df = t_df[t_df["目前進度"] == "已處理"]
        if done_df.empty: st.info("目前尚無已處理案件。")
        else: st.dataframe(done_df.drop(columns=["row_idx"]), use_container_width=True)

    with t5:
        st.dataframe(t_df.drop(columns=["row_idx"]), use_container_width=True)