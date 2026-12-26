import io
import os
import json
import subprocess
import tempfile
from datetime import datetime
import streamlit as st
from PIL import Image, ImageDraw, ImageFont, ImageOps
from streamlit_drawable_canvas import st_canvas
from docxtpl import DocxTemplate, InlineImage
from docx.shared import Mm
from google.genai import types
from config import (
    GEMINI_MODEL,
    DRIVE_INTERNAL_FOLDER_ID,
    DRIVE_CUSTOMER_FOLDER_ID,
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


def _safe_canvas_image(canvas_obj, width=520, height=180):
    """優先用 image_data，失敗時改用 json_data（筆畫座標）手動繪製，100% 避開 RuntimeError"""
    if canvas_obj is None:
        return None
    try:
        data = canvas_obj.image_data
        if data is not None:
            return Image.fromarray(data.astype("uint8"), "RGBA")
    except Exception:
        pass
    try:
        jdata = canvas_obj.json_data
        if jdata and jdata.get("objects"):
            img = Image.new("RGBA", (width, height), (255, 255, 255, 0))
            draw = ImageDraw.Draw(img)
            for obj in jdata["objects"]:
                path = obj.get("path")
                if not path:
                    continue
                stroke_color = obj.get("stroke", "#000000")
                stroke_width = max(int(obj.get("strokeWidth", 3)), 1)
                pts = []
                for cmd in path:
                    if not cmd:
                        continue
                    c = cmd[0]
                    if c in ("M", "L") and len(cmd) >= 3:
                        pts.append((float(cmd[1]), float(cmd[2])))
                    elif c == "Q" and len(cmd) >= 5:
                        pts.append((float(cmd[3]), float(cmd[4])))
                if len(pts) >= 2:
                    draw.line(pts, fill=stroke_color, width=stroke_width, joint="curve")
            return img
    except Exception:
        pass
    return None


def _load_watermark_font(font_size):
    """優先載入專案內的中文字型，找不到則退回可縮放的預設字型"""
    font_candidates = [
        "font.ttf.ttc",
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
            big_draw.text((x, y), label, font=font, fill=(255, 0, 0, 120))

    rotated = big_layer.rotate(30, expand=False)
    left = (rotated.width - w) // 2
    top = (rotated.height - h) // 2
    cropped = rotated.crop((left, top, left + w, top + h))

    combined = Image.alpha_composite(img, cropped).convert("RGB")
    out_buf = io.BytesIO()
    combined.save(out_buf, format="JPEG", quality=88)
    return out_buf.getvalue()


def _prepare_clean_bytes(f_obj):
    """將上傳照片轉為方向正確且大小適中的乾淨 JPG"""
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


def _merge_canvas_with_bg(bg_path, fg_img, target_width=600):
    """將背景底圖（車身圖/油表圖）與手繪紅線圖層 (PIL RGBA Image) 合成為一張 PNG bytes"""
    bg = Image.open(bg_path).convert("RGBA")
    ratio = target_width / float(bg.width)
    bg_resized = bg.resize((target_width, int(bg.height * ratio)), Image.Resampling.LANCZOS)

    if fg_img is not None:
        fg_resized = fg_img.convert("RGBA").resize(bg_resized.size, Image.Resampling.LANCZOS)
        combined = Image.alpha_composite(bg_resized, fg_resized).convert("RGB")
    else:
        combined = bg_resized.convert("RGB")

    buf = io.BytesIO()
    combined.save(buf, format="PNG")
    return buf.getvalue()


def generate_contract_docx(
    b,
    sig_bytes=None,
    extra_addr="",
    co_renter=None,
    insurance=None,
    car_cond_bytes=None,
    fuel_out_bytes=None,
    fuel_in_bytes=None,
    template_path="rental_contract.docx",
):
    """根據訂單資料、手寫簽名、共同承租人、保險、車身與油量標記，套印生成租賃合約書 (Word bytes)"""
    doc = DocxTemplate(template_path)
    now = datetime.now()
    sign_date = f"{now.year - 1911} 年 {now.month} 月 {now.day} 日"

    sig_inline = InlineImage(doc, io.BytesIO(sig_bytes), width=Mm(45)) if sig_bytes else ""
    co = co_renter or {}
    ins = insurance or {}
    ins_type = ins.get("type", "")
    add_safe = bool(ins.get("safe", False))
    add_excess = bool(ins.get("excess", False))

    def _box(cond):
        return "☑" if cond else "☐"

    context = {
        "booking_id": str(b.get("booking_id", "")),
        "sign_date": sign_date,
        "customer_name": str(b.get("customer_name", "")),
        "customer_id": str(b.get("customer_id_number", "")),
        "phone": str(b.get("phone", "")),
        "address": extra_addr or f"{b.get('rent_city', '')}{b.get('rent_district', '')}",
        "plate_no": str(b.get("vehicle_plate", "")),
        "start_datetime": str(b.get("start_datetime", "")),
        "end_datetime": str(b.get("end_datetime", "")),
        "pickup_store": str(b.get("pickup_store", "")),
        "return_store": str(b.get("return_store", "")),
        "pickup_mileage": str(b.get("pickup_mileage", "")),
        "return_mileage": str(b.get("return_mileage", "")),
        "total_rent": str(b.get("total_rent", "0") or "0"),
        "deposit": str(b.get("deposit", "0") or "0"),
        "balance": str(b.get("balance", "0") or "0"),
        "accessories": str(b.get("accessories", "")),
        "signature": sig_inline,
        # 共同承租人欄位
        "co_renter_name": str(co.get("name", "")),
        "co_renter_id": str(co.get("id_number", "")),
        "co_renter_phone": str(co.get("phone", "")),
        "co_renter_address": str(co.get("address", "")),
        # 保險型式勾選框
        "chk_ins_a": _box(ins_type == "A"),
        "chk_ins_b": _box(ins_type == "B"),
        "chk_ins_c": _box(ins_type == "C"),
        "chk_ins_d": _box(ins_type == "D"),
        # 安心保險勾選框
        "chk_safe_a": _box(ins_type == "A" and add_safe),
        "chk_safe_b": _box(ins_type == "B" and add_safe),
        "chk_safe_c": _box(ins_type == "C" and add_safe),
        "chk_safe_d": _box(ins_type == "D" and add_safe),
        # 超額險勾選框（僅 C / D 型）
        "chk_excess_c": _box(ins_type == "C" and add_excess),
        "chk_excess_d": _box(ins_type == "D" and add_excess),
        # 外觀狀況表與油量表
        "car_condition_img": InlineImage(doc, io.BytesIO(car_cond_bytes), width=Mm(120)) if car_cond_bytes else "",
        "fuel_out_img": InlineImage(doc, io.BytesIO(fuel_out_bytes), width=Mm(22)) if fuel_out_bytes else "",
        "fuel_in_img": InlineImage(doc, io.BytesIO(fuel_in_bytes), width=Mm(22)) if fuel_in_bytes else "",
    }
    doc.render(context)
    out_buf = io.BytesIO()
    doc.save(out_buf)
    return out_buf.getvalue()


def convert_docx_bytes_to_pdf(docx_bytes):
    """使用 LibreOffice 將 Word (.docx) bytes 轉換為 PDF bytes"""
    with tempfile.TemporaryDirectory() as tmpdir:
        in_path = os.path.join(tmpdir, "contract.docx")
        out_path = os.path.join(tmpdir, "contract.pdf")
        with open(in_path, "wb") as f:
            f.write(docx_bytes)
        subprocess.run(
            [
                "libreoffice",
                "--headless",
                "--convert-to",
                "pdf",
                "--outdir",
                tmpdir,
                in_path,
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        with open(out_path, "rb") as f:
            return f.read()


def render_handover_panel(b, key_prefix="ho"):
    """全螢幕獨立的 4 步驟電子交車頁面"""
    bid = b["booking_id"]
    st.subheader(f"📱 電子交車｜{b['vehicle_plate']}（{b['customer_name'] or '未填姓名'}）")
    st.caption(f"單號：`{bid}` ｜ 租期：{b['start_datetime']} ～ {b['end_datetime']}")

    step1, step2, step3, step4 = st.tabs([
        "① 拍證件 & 更新資料",
        "② 保險 & 核對收費",
        "③ 拍車、車傷 & 油量",
        "④ 簽名 & 生成合約書",
    ])

    # ==================== 步驟 1：拍證件、AI 辨識、更新承租人資料＆同步 customers ====================
    with step1:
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
                            st.session_state[f"{key_prefix}_lno_{bid}"] = str(parsed.get("license_number", ""))
                            st.session_state[f"{key_prefix}_lct_{bid}"] = str(parsed.get("city", "") or b.get("rent_city", ""))
                            st.session_state[f"{key_prefix}_lds_{bid}"] = str(parsed.get("district", "") or b.get("rent_district", ""))
                            st.session_state[f"{key_prefix}_ladr_{bid}"] = str(parsed.get("address", ""))
                            st.success("✅ AI 辨識完成！已自動填入下方欄位。")
                            st.rerun()
                        except Exception as e:
                            st.error(f"AI 辨識失敗：{e}")

        lic_data = st.session_state.get(f"ho_lic_data_{bid}") or {}

        st.divider()
        st.markdown("##### 📝 確認承租人資料並更新訂單＆客戶資料庫")

        def_name = str(lic_data.get("name", "") or b.get("customer_name", ""))
        def_id = str(lic_data.get("id_number", "") or b.get("customer_id_number", ""))
        def_bday = str(lic_data.get("birthday", "") or "")
        def_addr = str(lic_data.get("address", "") or "")
        def_phone = str(b.get("phone", "") or "")
        def_city = str(lic_data.get("city", "") or b.get("rent_city", "") or "")
        def_dist = str(lic_data.get("district", "") or b.get("rent_district", "") or "")
        def_lic_no = str(lic_data.get("license_number", "") or "")

        c1, c2, c3 = st.columns(3)
        d_name = c1.text_input("承租人姓名 *", value=def_name, key=f"{key_prefix}_lnm_{bid}")
        d_id = c2.text_input("身分證/證號 *", value=def_id, key=f"{key_prefix}_lid_{bid}")
        d_phone = c3.text_input("聯絡電話", value=def_phone, key=f"{key_prefix}_lph_{bid}")

        c4, c5, c6 = st.columns(3)
        d_bday = c4.text_input("出生日期 (YYYY-MM-DD)", value=def_bday, key=f"{key_prefix}_lbd_{bid}")
        d_lic_no = c5.text_input("駕照號碼/管轄編號", value=def_lic_no, key=f"{key_prefix}_lno_{bid}")
        d_city = c6.text_input("縣市", value=def_city, key=f"{key_prefix}_lct_{bid}")

        c7, c8 = st.columns([1, 2.5])
        d_dist = c7.text_input("鄉鎮市區", value=def_dist, key=f"{key_prefix}_lds_{bid}")
        d_addr = c8.text_input("戶籍/聯絡地址（同步 customers & 合約書）", value=def_addr, key=f"{key_prefix}_ladr_{bid}")

        sync_cust = st.checkbox("同時新增／更新至「客戶資料庫 (customers)」", value=True, key=f"{key_prefix}_sync_cust_{bid}")

        if st.button("📥 一鍵更新承租人資料＆上傳證件至 Google Drive", type="primary", use_container_width=True, key=f"{key_prefix}_apply_lic_{bid}"):
            clean_name = d_name.strip()
            clean_id = d_id.strip().upper()

            updated_b = dict(b)
            updated_b["start_datetime"] = protect_text_for_sheet(b["start_datetime"])
            updated_b["end_datetime"] = protect_text_for_sheet(b["end_datetime"])
            updated_b["pickup_datetime"] = protect_text_for_sheet(b["pickup_datetime"])
            updated_b["return_datetime"] = protect_text_for_sheet(b["return_datetime"])
            updated_b["picked_up"] = "TRUE" if b["picked_up"] else "FALSE"
            updated_b["returned"] = "TRUE" if b["returned"] else "FALSE"
            updated_b["phone"] = protect_phone_for_sheet(d_phone)
            updated_b["customer_name"] = clean_name
            updated_b["customer_id_number"] = clean_id
            updated_b["rent_city"] = d_city.strip()
            updated_b["rent_district"] = d_dist.strip()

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
                            fname = f"{b['booking_id']}_{clean_name or '客人'}_{clean_id}_{doc_label}.jpg"
                            _, file_url = upload_bytes_to_drive(
                                final_bytes, fname, "image/jpeg", DRIVE_INTERNAL_FOLDER_ID
                            )
                            uploaded_links.append(f"【{doc_label}:{file_url}】")
                        except Exception as e:
                            upload_errors.append(f"{doc_label}：{e}")

            if uploaded_links:
                updated_b["notes"] = f"{updated_b.get('notes', '')} {' '.join(uploaded_links)}".strip()

            ok_b, msg_b = update_booking_in_sheet(bid, updated_b)

            # 同步新增或更新客戶資料庫（保留既有聯絡資訊，並確實寫入縣市、鄉鎮區、詳細地址）
            cust_msg = ""
            if sync_cust and clean_id and clean_name:
                try:
                    all_custs = get_customers()
                    old_c = next((c for c in all_custs if c["id_number"] == clean_id), None)

                    city_val = d_city.strip()
                    dist_val = d_dist.strip()
                    addr_val = d_addr.strip()

                    # 若詳細地址開頭已包含縣市/鄉鎮區，自動剝除重複前綴
                    if city_val and addr_val.startswith(city_val):
                        addr_val = addr_val[len(city_val):].strip()
                    if dist_val and addr_val.startswith(dist_val):
                        addr_val = addr_val[len(dist_val):].strip()

                    new_note = f"生日:{d_bday.strip()} 駕照:{d_lic_no.strip()}".strip()
                    if old_c:
                        merged_notes = old_c.get("notes", "")
                        if d_bday.strip() and f"生日:{d_bday.strip()}" not in merged_notes:
                            merged_notes = f"{merged_notes} 生日:{d_bday.strip()}".strip()
                        if d_lic_no.strip() and f"駕照:{d_lic_no.strip()}" not in merged_notes:
                            merged_notes = f"{merged_notes} 駕照:{d_lic_no.strip()}".strip()

                        c_payload = {
                            "id_number": clean_id,
                            "name": clean_name,
                            "city": city_val or old_c.get("city", ""),
                            "district": dist_val or old_c.get("district", ""),
                            "address": addr_val or old_c.get("address", ""),
                            "phone": protect_phone_for_sheet(d_phone or old_c.get("phone", "")),
                            "phone2": protect_phone_for_sheet(old_c.get("phone2", "")),
                            "fax": old_c.get("fax", ""),
                            "email": old_c.get("email", ""),
                            "notes": merged_notes,
                        }
                        update_customer_in_sheet(clean_id, c_payload)
                        cust_msg = "（已同步更新客戶資料庫與地址）"
                    else:
                        c_payload = {
                            "id_number": clean_id,
                            "name": clean_name,
                            "city": city_val,
                            "district": dist_val,
                            "address": addr_val,
                            "phone": protect_phone_for_sheet(d_phone),
                            "phone2": "",
                            "fax": "",
                            "email": "",
                            "notes": new_note,
                        }
                        add_customer_to_sheet(c_payload)
                        cust_msg = "（已同步新增至客戶資料庫與地址）"
                    get_customers.clear()
                except Exception as e:
                    st.warning(f"訂單已更新，但同步客戶資料庫失敗：{e}")

            if upload_errors:
                st.error("⚠️ 部分證件上傳 Google Drive 失敗：\n" + "\n".join(upload_errors))
            elif uploaded_links:
                st.success(f"✅ 已成功上傳 {len(uploaded_links)} 張證件並更新承租人資料{cust_msg}！請前往「② 保險 & 核對收費」。")
            elif ok_b:
                st.success(f"✅ 已更新承租人資料{cust_msg}！請前往「② 保險 & 核對收費」。")

            if not upload_errors and ok_b:
                parent_prefix = key_prefix[:-3] if key_prefix.endswith("_ho") else key_prefix
                for suffix in ("csel", "nm", "cid", "ph", "ct", "ds"):
                    st.session_state.pop(f"{parent_prefix}_{suffix}_{bid}", None)
                st.rerun()

    # ==================== 步驟 2：保險加購、客人核對資料 & 收費確認 ====================
    with step2:
        has_co_renter = st.checkbox("👥 新增「共同承租人」", value=False, key=f"{key_prefix}_has_co_{bid}")
        co_renter_data = {}
        if has_co_renter:
            co1, co2 = st.columns(2)
            co_name = co1.text_input("共同承租人姓名", key=f"{key_prefix}_co_nm_{bid}")
            co_id = co2.text_input("共同承租人身分證/證號", key=f"{key_prefix}_co_id_{bid}")
            co3, co4 = st.columns(2)
            co_phone = co3.text_input("共同承租人電話", key=f"{key_prefix}_co_ph_{bid}")
            co_addr = co4.text_input("共同承租人地址", key=f"{key_prefix}_co_ad_{bid}")
            co_renter_data = {
                "name": co_name.strip(),
                "id_number": co_id.strip().upper(),
                "phone": co_phone.strip(),
                "address": co_addr.strip(),
            }

        st.divider()
        st.markdown("##### 🛡️ 選擇保險方案（確認是否加購）")
        ins_choice = st.radio(
            "保險型式",
            [
                "不選擇",
                "A型保險（丙式／任意險自付20,000／竊盜自負50%）",
                "B型保險（丙式／任意險自付10,000／竊盜自負30%）",
                "C型保險（乙式／任意險自付10,000／竊盜自負10%）《人氣熱門》",
                "D型保險（乙式／任意險自付0／竊盜自負10%）《人氣熱門》",
            ],
            key=f"{key_prefix}_ins_type_{bid}",
        )
        ins_code = ins_choice[0] if ins_choice[0] in ("A", "B", "C", "D") else ""
        ic1, ic2 = st.columns(2)
        add_safe = False
        add_excess = False
        if ins_code in ("A", "B"):
            add_safe = ic1.checkbox("加購「安心保險 NT$600/天」（出險免營業損失）", key=f"{key_prefix}_ins_safe_{bid}")
        elif ins_code in ("C", "D"):
            add_safe = ic1.checkbox("加購「安心保險 NT$400/天」（出險免營業損失）", key=f"{key_prefix}_ins_safe_{bid}")
            add_excess = ic2.checkbox("加購「超額險 NT$100/天」（財損提高至NT$200萬）", key=f"{key_prefix}_ins_ex_{bid}")
        insurance_data = {"type": ins_code, "safe": add_safe, "excess": add_excess}

        st.divider()
        st.markdown("##### ✅ 請客人核對資料是否正確")
        st.info(
            f"**承租人：** {b['customer_name'] or '-'}（證號：`{b['customer_id_number'] or '-'}` / 電話：`{b['phone'] or '-'}`）  \n"
            f"**租用車號：** {b['vehicle_plate']}  \n"
            f"**租期：** {b['start_datetime']} ～ {b['end_datetime']}  \n"
            f"**保險方案：** {ins_choice if ins_code else '未加選'}"
            f"{' ＋ 安心保險' if add_safe else ''}{' ＋ 超額險' if add_excess else ''}  \n"
            f"**租金總額：** NT$ {b['total_rent'] or '0'}｜**已付訂金：** NT$ {b['deposit'] or '0'}｜**應收餘款：** **NT$ {b['balance'] or '0'}**"
        )

        st.markdown("##### 💰 現場收費確認")
        pc1, pc2 = st.columns(2)
        pay_method = pc1.selectbox("付款方式", ["現金", "信用卡", "轉帳/匯款", "LINE Pay", "其他"], key=f"{key_prefix}_pay_method_{bid}")
        pay_amount = pc2.text_input("本次實收金額 (NT$)", value=str(b.get("balance", "0") or "0"), key=f"{key_prefix}_pay_amt_{bid}")
        paid_confirmed = st.checkbox("已確認核對無誤並完成收費（可繼續拍車況）", key=f"{key_prefix}_paid_ok_{bid}")

        if paid_confirmed:
            st.success(f"💰 已完成收費確認：{pay_method} **NT$ {pay_amount}**，請切換至「③ 拍車、車傷 & 油量」繼續！")

    # ==================== 步驟 3：拍車子照片、劃車傷、標記油量 ====================
    with step3:
        if not st.session_state.get(f"{key_prefix}_paid_ok_{bid}", False):
            st.warning("💡 提醒：尚未在「② 保險 & 核對收費」勾選完成收費確認。")

        st.markdown("##### 📸 拍攝出車外觀照片（可一次選擇/拍攝多張）")
        car_photos = st.file_uploader(
            "上傳或拍攝車身環車照（車頭、車尾、左右側、內裝等）",
            type=["jpg", "jpeg", "png", "webp"],
            accept_multiple_files=True,
            key=f"{key_prefix}_car_photos_{bid}",
        )
        if car_photos:
            st.caption(f"已選取 {len(car_photos)} 張車況照片")
            if st.button("☁️ 將車況照片備份至 Google Drive（客人交車資料夾）", use_container_width=True, key=f"{key_prefix}_up_car_photos_{bid}"):
                up_ok = 0
                up_err = []
                with st.spinner("上傳車況照片至 Google Drive 中..."):
                    for idx, pf in enumerate(car_photos, start=1):
                        try:
                            p_bytes = _prepare_clean_bytes(pf)
                            fname = f"{b['booking_id']}_{b['vehicle_plate']}_出車照_{idx}.jpg"
                            upload_bytes_to_drive(p_bytes, fname, "image/jpeg", DRIVE_CUSTOMER_FOLDER_ID)
                            up_ok += 1
                        except Exception as e:
                            up_err.append(f"第 {idx} 張：{e}")
                if up_ok:
                    st.success(f"✅ 已成功上傳 {up_ok} 張出車照片至 Google Drive！")
                if up_err:
                    st.error("⚠️ 部分照片上傳失敗：\n" + "\n".join(up_err))

        st.divider()
        st.markdown("##### 🚘 出車外觀狀況表（用手指/觸控筆直接畫紅線標記車傷）")
        car_type = st.radio(
            "選擇車型底圖",
            ["轎車", "九人座"],
            horizontal=True,
            key=f"{key_prefix}_car_type_{bid}",
        )
        car_bg_path = "car_sedan.png" if car_type == "轎車" else "car_van.png"
        car_cond_bytes = None
        if os.path.exists(car_bg_path):
            bg_img = Image.open(car_bg_path).convert("RGBA")
            c_w = 560
            c_h = int(bg_img.height * (c_w / float(bg_img.width)))
            car_canvas = st_canvas(
                fill_color="rgba(255, 0, 0, 0)",
                stroke_width=3,
                stroke_color="#ff0000",
                background_image=bg_img.resize((c_w, c_h)),
                height=c_h,
                width=c_w,
                drawing_mode="freedraw",
                key=f"{key_prefix}_car_cv_{bid}_{car_type}",
            )
            car_fg = _safe_canvas_image(car_canvas, width=c_w, height=c_h)
            car_cond_bytes = _merge_canvas_with_bg(car_bg_path, car_fg, target_width=c_w)
        else:
            st.caption(f"💡 尚未上傳 `{car_bg_path}`，上傳後即可直接在車身圖上畫刮傷。")

        st.divider()
        st.markdown("##### ⛽ 油量標記（用紅筆劃出目前油位刻度）")
        fuel_out_bytes = None
        fuel_in_bytes = None
        if os.path.exists("fuel_gauge.png"):
            fg_img = Image.open("fuel_gauge.png").convert("RGBA")
            f_w = 180
            f_h = int(fg_img.height * (f_w / float(fg_img.width)))
            fc1, fc2 = st.columns(2)
            with fc1:
                st.caption("出車油量")
                fo_canvas = st_canvas(
                    fill_color="rgba(255, 0, 0, 0)",
                    stroke_width=4,
                    stroke_color="#ff0000",
                    background_image=fg_img.resize((f_w, f_h)),
                    height=f_h,
                    width=f_w,
                    drawing_mode="freedraw",
                    key=f"{key_prefix}_fo_cv_{bid}",
                )
                fo_fg = _safe_canvas_image(fo_canvas, width=f_w, height=f_h)
                fuel_out_bytes = _merge_canvas_with_bg("fuel_gauge.png", fo_fg, target_width=f_w)
            with fc2:
                st.caption("回車油量")
                fi_canvas = st_canvas(
                    fill_color="rgba(255, 0, 0, 0)",
                    stroke_width=4,
                    stroke_color="#ff0000",
                    background_image=fg_img.resize((f_w, f_h)),
                    height=f_h,
                    width=f_w,
                    drawing_mode="freedraw",
                    key=f"{key_prefix}_fi_cv_{bid}",
                )
                fi_fg = _safe_canvas_image(fi_canvas, width=f_w, height=f_h)
                fuel_in_bytes = _merge_canvas_with_bg("fuel_gauge.png", fi_fg, target_width=f_w)
        else:
            st.caption("💡 尚未上傳 `fuel_gauge.png`，上傳後即可在油表上畫刻度。")

    # ==================== 步驟 4：客人簽名 & 生成合約書 (Word + PDF) ====================
    with step4:
        st.markdown(
            f"**最終簽署摘要：**  \n"
            f"- 承租人：**{b['customer_name'] or '-'}**（證號：`{b['customer_id_number'] or '-'}`）  \n"
            f"- 車號：**{b['vehicle_plate']}**（出車里程：`{b.get('pickup_mileage') or '-'}` / 回車里程：`{b.get('return_mileage') or '-'}`）  \n"
            f"- 租期：**{b['start_datetime']} ～ {b['end_datetime']}**  \n"
            f"- 收費狀態：{'✅ 已確認收費' if st.session_state.get(f'{key_prefix}_paid_ok_{bid}') else '⏳ 尚未勾選收費'}"
        )

        st.divider()
        st.markdown("##### ✍️ 承租人手寫簽名")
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
            sig_img = _safe_canvas_image(canvas_result, width=520, height=180)
            if sig_img is not None:
                buf = io.BytesIO()
                sig_img.save(buf, format="PNG")
                st.session_state[f"ho_sig_bytes_{bid}"] = buf.getvalue()
                st.success("✅ 簽名已暫存！現在可以直接生成合約書。")
            else:
                st.warning("請先在上方簽名框內簽名。")

        sig_bytes = st.session_state.get(f"ho_sig_bytes_{bid}")
        if sig_bytes:
            sc2.image(sig_bytes, width=220, caption="已暫存的客人簽名")

        st.divider()
        st.markdown("##### 📄 生成租賃合約書（自動嵌入保險、車況、油量、簽名並轉成 PDF）")
        if not os.path.exists("rental_contract.docx"):
            st.info("💡 尚未在 GitHub 上傳 **`rental_contract.docx`** 合約範本檔。上傳後即可一鍵套印合約書！")
        else:
            cb1, cb2 = st.columns(2)
            if cb1.button("📄 一鍵生成合約書 (Word + PDF)", type="primary", use_container_width=True, key=f"{key_prefix}_gen_doc_{bid}"):
                try:
                    extra_addr = st.session_state.get(f"{key_prefix}_ladr_{bid}", "")
                    docx_bytes = generate_contract_docx(
                        b,
                        sig_bytes=sig_bytes,
                        extra_addr=extra_addr,
                        co_renter=co_renter_data,
                        insurance=insurance_data,
                        car_cond_bytes=car_cond_bytes,
                        fuel_out_bytes=fuel_out_bytes,
                        fuel_in_bytes=fuel_in_bytes,
                    )
                    st.session_state[f"ho_contract_bytes_{bid}"] = docx_bytes

                    with st.spinner("正在將合約書轉成 PDF（約需 3～5 秒）..."):
                        pdf_bytes = convert_docx_bytes_to_pdf(docx_bytes)
                        st.session_state[f"ho_contract_pdf_{bid}"] = pdf_bytes

                    st.success("✅ 合約書 Word 與 PDF 皆已生成！")
                except Exception as e:
                    st.error(f"合約書生成或轉 PDF 失敗：{e}")

            pdf_bytes = st.session_state.get(f"ho_contract_pdf_{bid}")
            if pdf_bytes:
                pdf_name = f"租車合約書_{b['vehicle_plate']}_{b['customer_name'] or '客人'}_{b['booking_id']}.pdf"
                cb2.download_button(
                    label="⬇️ 下載合約書 (.pdf)",
                    data=pdf_bytes,
                    file_name=pdf_name,
                    mime="application/pdf",
                    use_container_width=True,
                    key=f"{key_prefix}_dl_pdf_{bid}",
                )
                if st.button("☁️ 將 PDF 合約書備份至 Google Drive（客人交車資料夾）", use_container_width=True, key=f"{key_prefix}_up_pdf_{bid}"):
                    with st.spinner("上傳 PDF 至 Google Drive..."):
                        try:
                            _, file_url = upload_bytes_to_drive(
                                pdf_bytes,
                                pdf_name,
                                "application/pdf",
                                DRIVE_CUSTOMER_FOLDER_ID,
                            )
                            st.success(f"✅ PDF 合約書已成功備份至 Google Drive！[點此查看檔案]({file_url})")
                        except Exception as e:
                            st.error(f"PDF 上傳失敗：{e}")
