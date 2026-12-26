import io
import os
import json
import streamlit as st
from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps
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


def _load_watermark_font(font_size):
    """優先載入專案內的 font.ttf 中文字型，找不到則退回系統預設字型"""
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
    return ImageFont.load_default(), False


def auto_crop_borders(img, tol=28, pad_ratio=0.02):
    """自動裁剪照片四邊多餘的單色背景/邊框，並保留些許安全邊距"""
    rgb = img.convert("RGB")
    w, h = rgb.size
    if w < 100 or h < 100:
        return img

    # 取左上角像素作為背景基準色
    bg_color = rgb.getpixel((0, 0))
    bg = Image.new("RGB", rgb.size, bg_color)
    diff = ImageChops.difference(rgb, bg).convert("L")
    # 超過容忍值才視為證件本體，避免光影雜訊干擾
    mask = diff.point(lambda p: 255 if p > tol else 0)
    bbox = mask.getbbox()

    if not bbox:
        return img

    # 防呆：如果裁完面積小於原圖 25%，代表背景太雜亂不適合自動裁，保留原圖避免誤切
    cw = bbox[2] - bbox[0]
    ch = bbox[3] - bbox[1]
    if cw * ch < w * h * 0.25:
        return img

    # 往外補一點安全邊距，避免貼到證件邊緣
    pad_x = int(cw * pad_ratio)
    pad_y = int(ch * pad_ratio)
    left = max(0, bbox[0] - pad_x)
    top = max(0, bbox[1] - pad_y)
    right = min(w, bbox[2] + pad_x)
    bottom = min(h, bbox[3] + pad_y)
    return img.crop((left, top, right, bottom))


def add_rental_watermark(file_bytes, watermark_text="限租車使用", auto_crop=True):
    """自動裁剪四邊 ＋ 為證件照片加上大字半透明斜向重複浮水印（無日期），並轉為 JPG 位元組"""
    img = Image.open(io.BytesIO(file_bytes))
    # 自動修正手機/iPad 拍照的方向 EXIF
    img = ImageOps.exif_transpose(img).convert("RGBA")

    # 1. 自動裁剪四邊多餘背景
    if auto_crop:
        img = auto_crop_borders(img)

    w, h = img.size
    # 適度縮圖避免原圖過大上傳逾時（最長邊 1600px，證件字跡依然非常清晰）
    max_side = 1600
    if max(w, h) > max_side:
        scale = max_side / float(max(w, h))
        img = img.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)
        w, h = img.size

    # 2. 建立透明浮水印圖層
    txt_layer = Image.new("RGBA", (w, h), (255, 255, 255, 0))
    draw = ImageDraw.Draw(txt_layer)

    # 字體加大（由 0.065 調整為 0.11）
    font_size = max(int(min(w, h) * 0.11), 38)
    font, is_cjk = _load_watermark_font(font_size)
    label = watermark_text if is_cjk else "FOR RENTAL USE ONLY"

    # 計算單個文字寬高
    bbox = draw.textbbox((0, 0), label, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]

    # 在比原圖大的畫布上平鋪斜向浮水印
    diag = int((w**2 + h**2) ** 0.5)
    big_layer = Image.new("RGBA", (diag * 2, diag * 2), (255, 255, 255, 0))
    big_draw = ImageDraw.Draw(big_layer)

    step_x = max(tw + int(font_size * 1.4), 240)
    step_y = max(th + int(font_size * 2.0), 200)

    for y in range(0, diag * 2, step_y):
        for x in range(0, diag * 2, step_x):
            big_draw.text(
                (x, y),
                label,
                font=font,
                fill=(255, 0, 0, 115),  # 加深一點的半透明紅色，更醒目
            )

    rotated = big_layer.rotate(30, expand=False)
    left = (rotated.width - w) // 2
    top = (rotated.height - h) // 2
    cropped = rotated.crop((left, top, left + w, top + h))

    combined = Image.alpha_composite(img, cropped).convert("RGB")
    out_buf = io.BytesIO()
    combined.save(out_buf, format="JPEG", quality=88)
    return out_buf.getvalue()


def render_handover_panel(b, key_prefix="ho"):
    bid = b["booking_id"]
    with st.expander("📱 無紙化電子交車（證件正反面 AI 辨識 ＋ 自動裁邊浮水印 ＋ 平板簽名）", expanded=False):
        ho_tab1, ho_tab2 = st.tabs(["🪪 1. 拍證件（正反面）AI 辨識 & 存檔", "✍️ 2. 客人核對與平板簽名"])

        # -------------------- 分頁 1：4張證件正反面 & Google Drive 內部備份 --------------------
        with ho_tab1:
            st.caption("iPad 點擊「Browse files」後選「拍照」即可直接開啟後鏡頭。上傳 Google Drive 時會**自動裁剪四邊並加上「限租車使用」大字浮水印**。")

            r1c1, r1c2 = st.columns(2)
            with r1c1:
                lic_front = st.file_uploader("1️⃣ 駕照正面 *", type=["jpg", "jpeg", "png", "webp"], key=f"{key_prefix}_lf_{bid}")
                if lic_front:
                    st.image(lic_front, width=220, caption="駕照正面（上傳時自動裁邊＋浮水印）")
            with r1c2:
                lic_back = st.file_uploader("2️⃣ 駕照反面", type=["jpg", "jpeg", "png", "webp"], key=f"{key_prefix}_lb_{bid}")
                if lic_back:
                    st.image(lic_back, width=220, caption="駕照反面（上傳時自動裁邊＋浮水印）")

            r2c1, r2c2 = st.columns(2)
            with r2c1:
                id_front = st.file_uploader("3️⃣ 身分證正面", type=["jpg", "jpeg", "png", "webp"], key=f"{key_prefix}_idf_{bid}")
                if id_front:
                    st.image(id_front, width=220, caption="身分證正面（上傳時自動裁邊＋浮水印）")
            with r2c2:
                id_back = st.file_uploader("4️⃣ 身分證反面", type=["jpg", "jpeg", "png", "webp"], key=f"{key_prefix}_idb_{bid}")
                if id_back:
                    st.image(id_back, width=220, caption="身分證反面（上傳時自動裁邊＋浮水印）")

            ai_target_file = lic_front or id_front

            if ai_target_file:
                if st.button("🤖 AI 自動辨識證件文字資料", type="primary", key=f"{key_prefix}_ai_lic_btn_{bid}"):
                    ai_client = get_gemini_client()
                    if not ai_client:
                        st.error("尚未設定 `GEMINI_API_KEY`，無法使用 AI 辨識。")
                    else:
                        with st.spinner("Gemini AI 辨識證件中..."):
                            try:
                                # AI 辨識使用原圖（未加浮水印），辨識率最高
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
                wm_col, crop_col = st.columns([2, 1])
                wm_text = wm_col.text_input(
                    "浮水印文字",
                    value="限租車使用",
                    key=f"{key_prefix}_wm_{bid}",
                )
                do_auto_crop = crop_col.checkbox(
                    "自動裁剪四邊",
                    value=True,
                    key=f"{key_prefix}_crop_{bid}",
                )
                c1, c2 = st.columns(2)
                d_name = c1.text_input("姓名", value=str(lic_data.get("name", b.get("customer_name", ""))), key=f"{key_prefix}_lnm_{bid}")
                d_id = c2.text_input("身分證/證號", value=str(lic_data.get("id_number", b.get("customer_id_number", ""))), key=f"{key_prefix}_lid_{bid}")
                c3, c4 = st.columns(2)
                d_bday = c3.text_input("出生日期", value=str(lic_data.get("birthday", "")), key=f"{key_prefix}_lbd_{bid}")
                d_addr = c4.text_input("戶籍/聯絡地址", value=str(lic_data.get("address", "")), key=f"{key_prefix}_ladr_{bid}")

                if st.button("📥 一鍵更新訂單＆裁邊加浮水印上傳至 Google Drive", type="primary", key=f"{key_prefix}_apply_lic_{bid}"):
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
                    with st.spinner("正在自動裁剪四邊、加上浮水印並上傳至 Google Drive..."):
                        for doc_label, f_obj in docs_to_upload:
                            if f_obj is not None:
                                try:
                                    # 自動裁邊 ＋ 加上「限租車使用」大字浮水印（無日期）
                                    watermarked_bytes = add_rental_watermark(
                                        f_obj.getvalue(),
                                        watermark_text=wm_text.strip() or "限租車使用",
                                        auto_crop=do_auto_crop,
                                    )
                                    fname = f"{b['booking_id']}_{d_name.strip() or '客人'}_{d_id.strip().upper()}_{doc_label}.jpg"
                                    _, file_url = upload_bytes_to_drive(
                                        watermarked_bytes, fname, "image/jpeg", DRIVE_INTERNAL_FOLDER_ID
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
                        st.success(f"✅ 已成功裁邊並加上「{wm_text.strip() or '限租車使用'}」浮水印，上傳 {len(uploaded_links)} 張證件至 Google Drive！{msg_c}")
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
