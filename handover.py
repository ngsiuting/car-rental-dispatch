import io
import os
import json
import streamlit as st
from PIL import Image, ImageDraw, ImageFont, ImageOps
from streamlit_drawable_canvas import st_canvas
from google.genai import types
from config import (
    GEMINI_MODEL,
    DRIVE_INTERNAL_FOLDER_ID,
    protect_text_for_sheet,
    protect_phone_for_sheet,
)
from api_sheets import (
    get_gemini_client,
    upload_bytes_to_drive,
    update_booking_in_sheet,
    get_customers,
    add_customer_to_sheet,
    update_customer_in_sheet,
)

# 嘗試載入手動裁切元件
try:
    from streamlit_cropper import st_cropper
    HAS_CROPPER = True
except ImportError:
    HAS_CROPPER = False


def _load_watermark_font(font_size):
    """優先載入專案內的 font.ttf 中文字型，找不到則退回可縮放的預設字型"""
    font_candidates = [
        "font.ttf",
        "NotoSansTC-Regular.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]
    for path in font_candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, font_size), True
            except Exception:
                continue
    try:
        return ImageFont.load_default(size=font_size), False
    except TypeError:
        return ImageFont.load_default(), False


def add_rental_watermark(file_bytes, watermark_text="限租車使用"):
    """加上大字半透明紅色斜向重複浮水印（無日期）"""
    img = Image.open(io.BytesIO(file_bytes))
    img = ImageOps.exif_transpose(img).convert("RGBA")

    w, h = img.size
    max_side = 1600
    if max(w, h) > max_side:
        scale = max_side / float(max(w, h))
        img = img.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)
        w, h = img.size

    txt_layer = Image.new("RGBA", (w, h), (255, 255, 255, 0))
    draw = ImageDraw.Draw(txt_layer)

    font_size = max(int(min(w, h) * 0.11), 40)
    font, is_cjk = _load_watermark_font(font_size)
    label = watermark_text if is_cjk else "FOR RENTAL USE ONLY"

    bbox = draw.textbbox((0, 0), label, font=font)
    tw = max(bbox[2] - bbox[0], 100)
    th = max(bbox[3] - bbox[1], 30)

    diag = int((w**2 + h**2) ** 0.5)
    big_layer = Image.new("RGBA", (diag * 2, diag * 2), (255, 255, 255, 0))
    big_draw = ImageDraw.Draw(big_layer)

    step_x = max(tw + int(font_size * 1.3), 240)
    step_y = max(th + int(font_size * 1.9), 180)

    for y in range(0, diag * 2, step_y):
        for x in range(0, diag * 2, step_x):
            big_draw.text(
                (x, y),
                label,
                font=font,
                fill=(255, 0, 0, 120),
            )

    rotated = big_layer.rotate(30, expand=False)
    left = (rotated.width - w) // 2
    top = (rotated.height - h) // 2
    cropped = rotated.crop((left, top, left + w, top + h))

    combined = Image.alpha_composite(img, cropped).convert("RGB")
    out_buf = io.BytesIO()
    combined.save(out_buf, format="JPEG", quality=88)
    return out_buf.getvalue()


def _prepare_clean_bytes(f_obj):
    """將上傳照片轉為方向正確且大小適中的乾淨 JPG（專門給 AI 辨識用）"""
    raw_img = Image.open(io.BytesIO(f_obj.getvalue()))
    raw_img = ImageOps.exif_transpose(raw_img).convert("RGB")
    w, h = raw_img.size
    if max(w, h) > 1600:
        scale = 1600.0 / float(max(w, h))
        raw_img = raw_img.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    raw_img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _preview_and_crop_doc(f_obj, doc_label, key_id, wm_text):
    """支援手動旋轉拉正、手指拖曳裁切，並即時預覽「限租車使用」浮水印"""
    raw_img = Image.open(io.BytesIO(f_obj.getvalue()))
    raw_img = ImageOps.exif_transpose(raw_img).convert("RGB")

    angle = st.slider(
        f"🔄 {doc_label} 旋轉拉正（度）",
        min_value=-45,
        max_value=45,
        value=0,
        step=1,
        key=f"rot_{key_id}",
    )
    if angle != 0:
        raw_img = raw_img.rotate(-angle, expand=True, fillcolor=(255, 255, 255))

    use_manual = False
    if HAS_CROPPER:
        use_manual = st.checkbox(f"✂️ 手動框選裁切「{doc_label}」", value=False, key=f"mcrop_{key_id}")
    else:
        st.caption("（提示：在 requirements.txt 加入 `streamlit-cropper` 即可啟用手指拖曳裁切）")

    if use_manual and HAS_CROPPER:
        st.caption("拖曳紅色框的四個角落，框住證件本身即可：")
        cropped_img = st_cropper(
            raw_img,
            realtime_update=True,
            box_color="#ef4444",
            aspect_ratio=None,
            key=f"cropper_{key_id}",
        )
        buf = io.BytesIO()
        cropped_img.convert("RGB").save(buf, format="JPEG", quality=92)
        final_bytes = add_rental_watermark(buf.getvalue(), wm_text)
    else:
        buf = io.BytesIO()
        raw_img.save(buf, format="JPEG", quality=92)
        final_bytes = add_rental_watermark(buf.getvalue(), wm_text)

    st.image(final_bytes, width=260, caption=f"{doc_label}（最終上傳預覽）")
    return final_bytes


def render_handover_panel(b, key_prefix="ho"):
    bid = b["booking_id"]
    with st.expander("📱 無紙化電子交車（證件正反面 AI 辨識 ＋ 手動裁切浮水印 ＋ 平板簽名）", expanded=False):
        ho_tab1, ho_tab2 = st.tabs(["🪪 1. 拍證件（正反面）AI 辨識 & 存檔", "✍️ 2. 客人核對與平板簽名"])

        with ho_tab1:
            st.caption("iPad 點擊「Browse files」後選「拍照」即可開啟後鏡頭。可自由**手動旋轉拉正、框選裁切**，上傳時自動加上「限租車使用」浮水印。")

            wm_text = st.text_input("浮水印文字", value="限租車使用", key=f"{key_prefix}_wm_{bid}")
            wm_val = wm_text.strip() or "限租車使用"

            final_lf = final_lb = final_idf = final_idb = None

            r1c1, r1c2 = st.columns(2)
            with r1c1:
                lic_front = st.file_uploader("1️⃣ 駕照正面 *", type=["jpg", "jpeg", "png", "webp"], key=f"{key_prefix}_lf_{bid}")
                if lic_front:
                    final_lf = _preview_and_crop_doc(lic_front, "駕照正面", f"{key_prefix}_lf_{bid}", wm_val)
            with r1c2:
                lic_back = st.file_uploader("2️⃣ 駕照反面", type=["jpg", "jpeg", "png", "webp"], key=f"{key_prefix}_lb_{bid}")
                if lic_back:
                    final_lb = _preview_and_crop_doc(lic_back, "駕照反面", f"{key_prefix}_lb_{bid}", wm_val)

            r2c1, r2c2 = st.columns(2)
            with r2c1:
                id_front = st.file_uploader("3️⃣ 身分證正面", type=["jpg", "jpeg", "png", "webp"], key=f"{key_prefix}_idf_{bid}")
                if id_front:
                    final_idf = _preview_and_crop_doc(id_front, "身分證正面", f"{key_prefix}_idf_{bid}", wm_val)
            with r2c2:
                id_back = st.file_uploader("4️⃣ 身分證反面", type=["jpg", "jpeg", "png", "webp"], key=f"{key_prefix}_idb_{bid}")
                if id_back:
                    final_idb = _preview_and_crop_doc(id_back, "身分證反面", f"{key_prefix}_idb_{bid}", wm_val)

            ai_target_file = lic_front or id_front

            if ai_target_file:
                if st.button("🤖 AI 自動辨識證件文字資料", type="primary", key=f"{key_prefix}_ai_lic_btn_{bid}"):
                    ai_client = get_gemini_client()
                    if not ai_client:
                        st.error("尚未設定 `GEMINI_API_KEY`，無法使用 AI 辨識。")
                    else:
                        with st.spinner("Gemini AI 辨識證件中..."):
                            try:
                                clean_bytes = _prepare_clean_bytes(ai_target_file)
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
                                        types.Part.from_bytes(data=clean_bytes, mime_type="image/jpeg"),
                                        prompt,
                                    ],
                                    config=types.GenerateContentConfig(response_mime_type="application/json"),
                                )
                                raw_text = resp.text.strip()
                                if raw_text.startswith("```"):
                                    raw_text = raw_text.strip("`").replace("json", "", 1).strip()
                                parsed = json.loads(raw_text)
                                st.session_state[f"ho_lic_data_{bid}"] = parsed
                                st.session_state[f"{key_prefix}_lnm_{bid}"] = str(parsed.get("name", "") or b.get("customer_name", ""))
                                st.session_state[f"{key_prefix}_lid_{bid}"] = str(parsed.get("id_number", "") or b.get("customer_id_number", ""))
                                st.session_state[f"{key_prefix}_lbd_{bid}"] = str(parsed.get("birthday", ""))
                                st.session_state[f"{key_prefix}_ladr_{bid}"] = str(parsed.get("address", ""))
                                st.success("✅ AI 辨識完成！已自動填入下方欄位，請確認後再按更新或加入客戶資料庫。")
                                st.rerun()
                            except Exception as e:
                                st.error(f"AI 辨識失敗：{e}")

            lic_data = st.session_state.get(f"ho_lic_data_{bid}") or {}

            # 移除 if 限制，讓「確認資料」與兩個按鈕隨時都看得到
            st.divider()
            st.markdown("##### 📝 確認資料（可分別更新訂單與加入客戶資料庫）")
            c1, c2 = st.columns(2)
            d_name = c1.text_input("姓名", value=str(lic_data.get("name", b.get("customer_name", ""))), key=f"{key_prefix}_lnm_{bid}")
            d_id = c2.text_input("身分證/證號", value=str(lic_data.get("id_number", b.get("customer_id_number", ""))), key=f"{key_prefix}_lid_{bid}")
            c3, c4 = st.columns(2)
            d_bday = c3.text_input("出生日期", value=str(lic_data.get("birthday", "")), key=f"{key_prefix}_lbd_{bid}")
            d_addr = c4.text_input("戶籍/聯絡地址", value=str(lic_data.get("address", "")), key=f"{key_prefix}_ladr_{bid}")

            btn_col1, btn_col2 = st.columns(2)

            # 按鈕 1：只更新訂單＆上傳證件至 Google Drive
            if btn_col1.button("📥 一鍵更新訂單＆上傳證件至 Google Drive", type="primary", use_container_width=True, key=f"{key_prefix}_apply_lic_{bid}"):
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
                    ("駕照正面", final_lf),
                    ("駕照反面", final_lb),
                    ("身分證正面", final_idf),
                    ("身分證反面", final_idb),
                ]
                uploaded_links = []
                upload_errors = []
                with st.spinner("正在將證件上傳至 Google Drive..."):
                    for doc_label, final_bytes in docs_to_upload:
                        if final_bytes is not None:
                            try:
                                fname = f"{b['booking_id']}_{d_name.strip() or '客人'}_{d_id.strip().upper()}_{doc_label}.jpg"
                                _, file_url = upload_bytes_to_drive(
                                    final_bytes, fname, "image/jpeg", DRIVE_INTERNAL_FOLDER_ID
                                )
                                uploaded_links.append(f"【{doc_label}:{file_url}】")
                            except Exception as e:
                                upload_errors.append(f"{doc_label}：{e}")

                if uploaded_links:
                    updated_b["notes"] = f"{updated_b.get('notes', '')} {' '.join(uploaded_links)}".strip()

                ok_b, msg_b = update_booking_in_sheet(bid, updated_b)

                if upload_errors:
                    st.error("⚠️ 部分證件上傳 Google Drive 失敗：\n" + "\n".join(upload_errors))
                elif uploaded_links:
                    st.success(f"✅ 已成功上傳 {len(uploaded_links)} 張證件至 Google Drive 並更新訂單！如欲同步至客戶表，請按右方按鈕。")
                elif ok_b:
                    st.success("✅ 已更新訂單資料！如欲同步至客戶表，請按右方按鈕。")

                if not upload_errors and ok_b:
                    parent_prefix = key_prefix[:-3] if key_prefix.endswith("_ho") else key_prefix
                    for suffix in ("csel", "nm", "cid", "ph", "ct", "ds"):
                        st.session_state.pop(f"{parent_prefix}_{suffix}_{bid}", None)
                    st.rerun()

            # 按鈕 2：手動新增 / 更新至客戶資料庫 (customers)
            if btn_col2.button("👤 新增 / 更新至客戶資料庫", use_container_width=True, key=f"{key_prefix}_sync_cust_{bid}"):
                clean_id = d_id.strip().upper()
                clean_name = d_name.strip()
                if not clean_id or not clean_name:
                    st.warning("請先確認「姓名」與「身分證/證號」皆已填寫，再加入客戶資料庫！")
                else:
                    c_payload = {
                        "id_number": clean_id,
                        "name": clean_name,
                        "city": str(lic_data.get("city", "")).strip(),
                        "district": str(lic_data.get("district", "")).strip(),
                        "address": d_addr.strip(),
                        "phone": protect_phone_for_sheet(b["phone"]),
                        "phone2": "",
                        "fax": "",
                        "email": "",
                        "notes": f"生日:{d_bday}" if d_bday else "",
                    }
                    existing = any(c["id_number"] == clean_id for c in get_customers())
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
