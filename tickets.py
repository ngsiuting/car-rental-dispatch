import io
import os
import json
import numpy as np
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

# 嘗試載入 OpenCV（自動偵測四邊形備援）
try:
    import cv2
    HAS_CV2 = True
except ImportError:
    HAS_CV2 = False

# 嘗試載入手動裁切元件
try:
    from streamlit_cropper import st_cropper
    HAS_CROPPER = True
except ImportError:
    HAS_CROPPER = False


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


def _order_points(pts):
    """將四個頂點依照 [左上, 右上, 右下, 左下] 排序"""
    rect = np.zeros((4, 2), dtype="float32")
    s = pts.sum(axis=1)
    rect[0] = pts[np.argmin(s)]
    rect[2] = pts[np.argmax(s)]
    diff = np.diff(pts, axis=1)
    rect[1] = pts[np.argmin(diff)]
    rect[3] = pts[np.argmax(diff)]
    return rect


def _four_point_transform(image_np, pts):
    """根據四個頂點進行透視變換，將歪斜證件拉成方正矩形"""
    rect = _order_points(pts)
    (tl, tr, br, bl) = rect

    width_a = np.sqrt(((br[0] - bl[0]) ** 2) + ((br[1] - bl[1]) ** 2))
    width_b = np.sqrt(((tr[0] - tl[0]) ** 2) + ((tr[1] - tl[1]) ** 2))
    max_width = max(int(width_a), int(width_b))

    height_a = np.sqrt(((tr[0] - br[0]) ** 2) + ((tr[1] - br[1]) ** 2))
    height_b = np.sqrt(((tl[0] - bl[0]) ** 2) + ((tl[1] - bl[1]) ** 2))
    max_height = max(int(height_a), int(height_b))

    dst = np.array([
        [0, 0],
        [max_width - 1, 0],
        [max_width - 1, max_height - 1],
        [0, max_height - 1],
    ], dtype="float32")

    matrix = cv2.getPerspectiveTransform(rect, dst)
    return cv2.warpPerspective(image_np, matrix, (max_width, max_height))


def auto_crop_opencv(img):
    """使用 OpenCV 偵測證件主體（相容圓角/反光/手指微遮），自動裁邊並拉正"""
    if not HAS_CV2:
        return None

    rgb_np = np.array(img.convert("RGB"))
    orig_h, orig_w = rgb_np.shape[:2]

    ratio = orig_h / 600.0
    small_w = max(1, int(orig_w / ratio))
    small = cv2.resize(rgb_np, (small_w, 600))

    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    edged = cv2.Canny(gray, 30, 100)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))
    closed = cv2.morphologyEx(edged, cv2.MORPH_CLOSE, kernel)

    contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None

    contours = sorted(contours, key=cv2.contourArea, reverse=True)[:5]
    small_area = float(small_w * 600)

    for c in contours:
        area = cv2.contourArea(c)
        if area < small_area * 0.08 or area > small_area * 0.95:
            continue

        peri = cv2.arcLength(c, True)
        approx = cv2.approxPolyDP(c, 0.04 * peri, True)
        if len(approx) == 4:
            pts = approx.reshape(4, 2).astype("float32") * ratio
            warped = _four_point_transform(rgb_np, pts)
            return Image.fromarray(warped).convert("RGBA")

        rect = cv2.minAreaRect(c)
        box = cv2.boxPoints(rect)
        pts = box.astype("float32") * ratio
        warped = _four_point_transform(rgb_np, pts)
        if warped.shape[0] > 50 and warped.shape[1] > 50:
            return Image.fromarray(warped).convert("RGBA")

    return None


def auto_crop_pil(img, tol=35, pad_ratio=0.015):
    """備援：比對四邊中位數背景色，裁掉多餘純色/漸層桌邊"""
    rgb = img.convert("RGB")
    w, h = rgb.size
    if w < 100 or h < 100:
        return img

    small_w = 400
    scale = small_w / float(w)
    small = rgb.resize((small_w, max(1, int(h * scale))), Image.Resampling.BILINEAR)
    sw, sh = small.size
    px = small.load()

    edge_r, edge_g, edge_b = [], [], []
    step = max(1, min(sw, sh) // 40)
    for x in range(0, sw, step):
        for y in (0, 1, sh - 2, sh - 1):
            r, g, b = px[x, y]
            edge_r.append(r); edge_g.append(g); edge_b.append(b)
    for y in range(0, sh, step):
        for x in (0, 1, sw - 2, sw - 1):
            r, g, b = px[x, y]
            edge_r.append(r); edge_g.append(g); edge_b.append(b)

    edge_r.sort(); edge_g.sort(); edge_b.sort()
    mid = len(edge_r) // 2
    bg_color = (edge_r[mid], edge_g[mid], edge_b[mid])

    bg = Image.new("RGB", (sw, sh), bg_color)
    diff = ImageChops.difference(small, bg).convert("L")
    mask = diff.point(lambda p: 255 if p > tol else 0)

    mpx = mask.load()
    col_hits = [sum(1 for y in range(sh) if mpx[x, y] > 0) for x in range(sw)]
    row_hits = [sum(1 for x in range(sw) if mpx[x, y] > 0) for y in range(sh)]

    col_thresh = max(3, int(sh * 0.08))
    row_thresh = max(3, int(sw * 0.08))

    valid_xs = [x for x, c in enumerate(col_hits) if c >= col_thresh]
    valid_ys = [y for y, r in enumerate(row_hits) if r >= row_thresh]

    if not valid_xs or not valid_ys:
        return img

    left = int(valid_xs[0] / scale)
    right = int((valid_xs[-1] + 1) / scale)
    top = int(valid_ys[0] / scale)
    bottom = int((valid_ys[-1] + 1) / scale)

    cw, ch = right - left, bottom - top
    if cw * ch < w * h * 0.20:
        return img

    pad_x = int(cw * pad_ratio)
    pad_y = int(ch * pad_ratio)
    return img.crop((
        max(0, left - pad_x),
        max(0, top - pad_y),
        min(w, right + pad_x),
        min(h, bottom + pad_y),
    ))


def add_rental_watermark(file_bytes, watermark_text="限租車使用", auto_crop=True):
    """裁邊（選用）＋ 加上大字半透明紅色斜向重複浮水印（無日期）"""
    img = Image.open(io.BytesIO(file_bytes))
    img = ImageOps.exif_transpose(img).convert("RGBA")

    if auto_crop:
        cropped_cv = auto_crop_opencv(img)
        if cropped_cv is not None:
            img = cropped_cv
        else:
            img = auto_crop_pil(img)

    w, h = img.size
    max_side = 1600
    if max(w, h) > max_side:
        scale = max_side / float(max(w, h))
        img = img.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)
        w, h = img.size

    txt_layer = Image.new("RGBA", (w, h), (255, 255, 255, 0))
    draw = ImageDraw.Draw(txt_layer)

    font_size = max(int(min(w, h) * 0.11), 38)
    font, is_cjk = _load_watermark_font(font_size)
    label = watermark_text if is_cjk else "FOR RENTAL USE ONLY"

    bbox = draw.textbbox((0, 0), label, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]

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
                fill=(255, 0, 0, 115),
            )

    rotated = big_layer.rotate(30, expand=False)
    left = (rotated.width - w) // 2
    top = (rotated.height - h) // 2
    cropped = rotated.crop((left, top, left + w, top + h))

    combined = Image.alpha_composite(img, cropped).convert("RGB")
    out_buf = io.BytesIO()
    combined.save(out_buf, format="JPEG", quality=88)
    return out_buf.getvalue()


def _preview_and_crop_doc(f_obj, doc_label, key_id, wm_text, do_auto_crop):
    """支援手動旋轉拉正、手指拖曳裁切，並即時預覽「限租車使用」浮水印"""
    raw_img = Image.open(io.BytesIO(f_obj.getvalue()))
    raw_img = ImageOps.exif_transpose(raw_img).convert("RGB")

    # 1. 手動旋轉拉正（-45° ~ +45°）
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

    # 2. 手動框選裁切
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
        final_bytes = add_rental_watermark(buf.getvalue(), wm_text, auto_crop=False)
    else:
        buf = io.BytesIO()
        raw_img.save(buf, format="JPEG", quality=92)
        final_bytes = add_rental_watermark(buf.getvalue(), wm_text, auto_crop=do_auto_crop)

    st.image(final_bytes, width=260, caption=f"{doc_label}（最終上傳預覽）")
    return final_bytes


def render_handover_panel(b, key_prefix="ho"):
    bid = b["booking_id"]
    with st.expander("📱 無紙化電子交車（證件正反面 AI 辨識 ＋ 手動裁切浮水印 ＋ 平板簽名）", expanded=False):
        ho_tab1, ho_tab2 = st.tabs(["🪪 1. 拍證件（正反面）AI 辨識 & 存檔", "✍️ 2. 客人核對與平板簽名"])

        with ho_tab1:
            st.caption("iPad 點擊「Browse files」後選「拍照」即可開啟後鏡頭。可自由**手動旋轉拉正、框選裁切**，上傳時自動加上「限租車使用」浮水印。")

            wm_col, crop_col = st.columns([2, 1])
            wm_text = wm_col.text_input("浮水印文字", value="限租車使用", key=f"{key_prefix}_wm_{bid}")
            do_auto_crop = crop_col.checkbox("自動裁邊（未手動裁切時套用）", value=True, key=f"{key_prefix}_crop_{bid}")
            wm_val = wm_text.strip() or "限租車使用"

            final_lf = final_lb = final_idf = final_idb = None

            r1c1, r1c2 = st.columns(2)
            with r1c1:
                lic_front = st.file_uploader("1️⃣ 駕照正面 *", type=["jpg", "jpeg", "png", "webp"], key=f"{key_prefix}_lf_{bid}")
                if lic_front:
                    final_lf = _preview_and_crop_doc(lic_front, "駕照正面", f"{key_prefix}_lf_{bid}", wm_val, do_auto_crop)
            with r1c2:
                lic_back = st.file_uploader("2️⃣ 駕照反面", type=["jpg", "jpeg", "png", "webp"], key=f"{key_prefix}_lb_{bid}")
                if lic_back:
                    final_lb = _preview_and_crop_doc(lic_back, "駕照反面", f"{key_prefix}_lb_{bid}", wm_val, do_auto_crop)

            r2c1, r2c2 = st.columns(2)
            with r2c1:
                id_front = st.file_uploader("3️⃣ 身分證正面", type=["jpg", "jpeg", "png", "webp"], key=f"{key_prefix}_idf_{bid}")
                if id_front:
                    final_idf = _preview_and_crop_doc(id_front, "身分證正面", f"{key_prefix}_idf_{bid}", wm_val, do_auto_crop)
            with r2c2:
                id_back = st.file_uploader("4️⃣ 身分證反面", type=["jpg", "jpeg", "png", "webp"], key=f"{key_prefix}_idb_{bid}")
                if id_back:
                    final_idb = _preview_and_crop_doc(id_back, "身分證反面", f"{key_prefix}_idb_{bid}", wm_val, do_auto_crop)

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
            has_any_file = any([final_lf, final_lb, final_idf, final_idb])

            if lic_data or has_any_file:
                st.divider()
                st.markdown("##### 📝 確認資料並一鍵上傳 Google Drive 內部證件夾")
                c1, c2 = st.columns(2)
                d_name = c1.text_input("姓名", value=str(lic_data.get("name", b.get("customer_name", ""))), key=f"{key_prefix}_lnm_{bid}")
                d_id = c2.text_input("身分證/證號", value=str(lic_data.get("id_number", b.get("customer_id_number", ""))), key=f"{key_prefix}_lid_{bid}")
                c3, c4 = st.columns(2)
                d_bday = c3.text_input("出生日期", value=str(lic_data.get("birthday", "")), key=f"{key_prefix}_lbd_{bid}")
                d_addr = c4.text_input("戶籍/聯絡地址", value=str(lic_data.get("address", "")), key=f"{key_prefix}_ladr_{bid}")

                if st.button("📥 一鍵更新訂單＆上傳證件至 Google Drive", type="primary", key=f"{key_prefix}_apply_lic_{bid}"):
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
                    with st.spinner("正在將裁切並加浮水印的證件上傳至 Google Drive..."):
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
                        st.success(f"✅ 已成功上傳 {len(uploaded_links)} 張證件至 Google Drive！{msg_c}")
                    elif ok_b:
                        st.success(f"✅ 已更新訂單資料！{msg_c}")

                    if not upload_errors and ok_b:
                        st.rerun()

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
