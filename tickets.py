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


def _preview_and_crop_doc(f_obj, doc_label, key_id, wm_text):
    """支援手動旋轉拉正、手指拖曳裁切，並即時預覽「限租車使用」浮水印"""
    raw_img = Image.open
