from __future__ import annotations

import base64
import hashlib
import html
import io
import logging
import os
import re
import secrets
import time
from collections import OrderedDict

import pillow_heif
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from PIL import Image, ImageOps

from app.config import settings
from app.ocr import CloudVisionOCR, LocalMangaOCR, format_bubbles_for_llm
from app.translator import DialogueItem, GeminiTextTranslator

pillow_heif.register_heif_opener()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("mangalens")

app = FastAPI(title="MangaLens Cloud Run", version="3.0.0")

_ocr_engine: LocalMangaOCR | CloudVisionOCR | None = None
_translator: GeminiTextTranslator | None = None
_response_cache: OrderedDict[str, tuple[bytes, str]] = OrderedDict()

CIRCLED_NUMS = [
    "①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧", "⑨", "⑩",
    "⑪", "⑫", "⑬", "⑭", "⑮", "⑯", "⑰", "⑱", "⑲", "⑳",
]


def _get_ocr() -> LocalMangaOCR | CloudVisionOCR:
    global _ocr_engine
    if _ocr_engine is None:
        if settings.ocr_engine in {"vision", "cloud-vision", "google-vision"}:
            _ocr_engine = CloudVisionOCR()
        else:
            _ocr_engine = LocalMangaOCR()
    return _ocr_engine


def _get_translator() -> GeminiTextTranslator:
    global _translator
    if _translator is None:
        _translator = GeminiTextTranslator()
    return _translator


def _verify_auth(x_access_token: str | None, query_token: str | None) -> None:
    expected = settings.access_token
    if not expected:
        return
    provided = (x_access_token or query_token or "").strip()
    if not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing access token.")


async def _extract_request_payload(request: Request) -> tuple[bytes | None, str]:
    """Extract (image_bytes, optional_client_ocr_text) from multipart form, JSON, or raw binary body."""
    content_type = (request.headers.get("content-type") or "").lower()

    if "multipart/form-data" in content_type:
        form = await request.form()
        image_bytes: bytes | None = None
        ocr_parts: list[str] = []
        for key, value in form.multi_items():
            if hasattr(value, "read"):
                data = await value.read()
                if data and image_bytes is None:
                    image_bytes = data
            else:
                text_val = str(value).strip()
                if text_val and key.lower() not in {"mode", "format", "token", "context", "lang"}:
                    ocr_parts.append(text_val)
        ocr_text = "\n".join(ocr_parts).strip()
        if image_bytes is None and not ocr_text:
            raise HTTPException(status_code=400, detail="Empty multipart form; expected image and/or text.")
        return image_bytes, ocr_text

    if "application/json" in content_type:
        payload = await request.json()
        ocr_text = str(payload.get("text") or payload.get("ocr_text") or "").strip()
        b64 = payload.get("image_base64") or payload.get("image") or ""
        image_bytes = None
        if b64:
            if "," in b64:
                b64 = b64.split(",", 1)[1]
            try:
                image_bytes = base64.b64decode(b64)
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Invalid base64 image: {exc}") from exc
        if image_bytes is None and not ocr_text:
            raise HTTPException(status_code=400, detail="Missing image_base64 or text in JSON payload.")
        return image_bytes, ocr_text

    if content_type.startswith("text/"):
        raw = await request.body()
        ocr_text = raw.decode("utf-8", errors="ignore").strip()
        if not ocr_text:
            raise HTTPException(status_code=400, detail="Empty text body.")
        return None, ocr_text

    raw = await request.body()
    if not raw:
        raise HTTPException(status_code=400, detail="Empty request body; expected screenshot image.")
    return raw, ""


def _decode_image(raw_bytes: bytes) -> Image.Image:
    try:
        img = Image.open(io.BytesIO(raw_bytes))
        img = ImageOps.exif_transpose(img)
        return img.convert("RGB")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Unsupported or corrupted image: {exc}") from exc


def _cache_get(key: str) -> tuple[bytes, str] | None:
    if key in _response_cache:
        _response_cache.move_to_end(key)
        return _response_cache[key]
    return None


def _cache_set(key: str, value: tuple[bytes, str]) -> None:
    if settings.cache_size <= 0:
        return
    _response_cache[key] = value
    _response_cache.move_to_end(key)
    while len(_response_cache) > settings.cache_size:
        _response_cache.popitem(last=False)


def _make_original_prefix(original: str) -> str:
    compact = re.sub(r"\s+", "", original or "")
    stripped = compact.lstrip("「『（(“\"'【《〈")
    target = stripped if stripped else compact
    if not target:
        return "…"
    if len(target) <= 2:
        return target
    return f"{target[:2]}…"


def _format_dialogue_text(items: list[DialogueItem]) -> str:
    if not items:
        return "（当前画面未识别到需要翻译的外语台词）"

    lines: list[str] = []
    for idx, item in enumerate(items):
        num = CIRCLED_NUMS[idx] if idx < len(CIRCLED_NUMS) else f"{idx + 1}."
        hint = _make_original_prefix(item.original)
        trans = re.sub(r"\s*\n+\s*", " ", item.translated.strip())
        lines.append(f"{num}【{hint}】{trans}")

    return "\n".join(lines)


def _build_split_html(cropped_image: Image.Image, items: list[DialogueItem]) -> str:
    """Build mobile split-screen viewer: top cropped manga + draggable divider + bottom scrollable translation."""
    preview = cropped_image.convert("RGB")
    w, h = preview.size
    longest = max(w, h)
    if longest > 1200:
        scale = 1200.0 / float(longest)
        preview = preview.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    preview.save(buf, format="JPEG", quality=86, optimize=True)
    img_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    if not items:
        items_html = '<div class="empty">（当前画面未识别到需要翻译的外语台词）</div>'
    else:
        rows: list[str] = []
        for idx, item in enumerate(items):
            num = CIRCLED_NUMS[idx] if idx < len(CIRCLED_NUMS) else f"{idx + 1}."
            hint = html.escape(_make_original_prefix(item.original))
            trans = html.escape(re.sub(r"\s*\n+\s*", " ", item.translated.strip()))
            rows.append(
                f'<div class="item"><span class="num">{num}</span>'
                f'<span class="hint">【{hint}】</span>'
                f'<span class="trans">{trans}</span></div>'
            )
        items_html = "\n".join(rows)

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=4,user-scalable=yes">
<title>MangaLens</title>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    height: 100%;
    height: 100dvh;
    width: 100%;
    overflow: hidden;
    background: #0d0d10;
    color: #f3f4f6;
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Helvetica Neue", sans-serif;
    -webkit-text-size-adjust: 100%;
  }}
  .wrap {{
    display: flex;
    flex-direction: column;
    height: 100%;
    height: 100dvh;
    width: 100%;
  }}
  #manga-pane {{
    height: 60%;
    min-height: 20%;
    max-height: 84%;
    background: #08080a;
    overflow: auto;
    -webkit-overflow-scrolling: touch;
    display: flex;
    align-items: center;
    justify-content: center;
    position: relative;
  }}
  #manga-pane.zoomed {{
    align-items: flex-start;
    justify-content: flex-start;
  }}
  #manga-img {{
    max-width: 100%;
    max-height: 100%;
    object-fit: contain;
    display: block;
    user-select: none;
    -webkit-user-select: none;
  }}
  #manga-pane.zoomed #manga-img {{
    max-height: none;
    width: 100%;
    height: auto;
  }}
  #zoom-btn {{
    position: absolute;
    right: 10px;
    bottom: 8px;
    background: rgba(24, 24, 30, 0.78);
    color: #e5e7eb;
    border: 1px solid rgba(255,255,255,0.18);
    border-radius: 14px;
    padding: 4px 10px;
    font-size: 12px;
    backdrop-filter: blur(6px);
    -webkit-backdrop-filter: blur(6px);
  }}
  #divider {{
    height: 22px;
    flex: 0 0 22px;
    background: #1a1a22;
    border-top: 1px solid #2b2b36;
    border-bottom: 1px solid #2b2b36;
    display: flex;
    align-items: center;
    justify-content: center;
    touch-action: none;
    cursor: row-resize;
  }}
  .pill {{
    width: 44px;
    height: 4px;
    border-radius: 99px;
    background: #6b7280;
  }}
  #trans-pane {{
    flex: 1 1 auto;
    min-height: 16%;
    overflow-y: auto;
    -webkit-overflow-scrolling: touch;
    background: #141419;
    padding: 10px 14px 28px 14px;
  }}
  .item {{
    padding: 7px 0;
    border-bottom: 1px solid rgba(255,255,255,0.07);
    font-size: 15px;
    line-height: 1.5;
    word-break: break-word;
  }}
  .item:last-child {{ border-bottom: none; }}
  .num {{
    color: #9ca3af;
    margin-right: 2px;
    font-weight: 600;
  }}
  .hint {{
    color: #fbbf24;
    font-weight: 600;
    margin-right: 4px;
  }}
  .trans {{ color: #f9fafb; }}
  .empty {{
    color: #9ca3af;
    text-align: center;
    padding: 24px 0;
    font-size: 14px;
  }}
</style>
</head>
<body>
<div class="wrap">
  <div id="manga-pane">
    <img id="manga-img" src="data:image/jpeg;base64,{img_b64}" alt="manga">
    <button id="zoom-btn" type="button">放大铺满</button>
  </div>
  <div id="divider" aria-label="拖动调整大小"><div class="pill"></div></div>
  <div id="trans-pane">{items_html}</div>
</div>
<script>
(function() {{
  var manga = document.getElementById('manga-pane');
  var divider = document.getElementById('divider');
  var zoomBtn = document.getElementById('zoom-btn');
  var dragging = false;

  zoomBtn.addEventListener('click', function() {{
    var zoomed = manga.classList.toggle('zoomed');
    zoomBtn.textContent = zoomed ? '完整适应' : '放大铺满';
  }});

  function setHeight(clientY) {{
    var vh = window.innerHeight || document.documentElement.clientHeight;
    var pct = Math.max(20, Math.min(84, (clientY / vh) * 100));
    manga.style.height = pct.toFixed(1) + '%';
  }}

  divider.addEventListener('touchstart', function(e) {{
    dragging = true;
    e.preventDefault();
  }}, {{ passive: false }});

  window.addEventListener('touchmove', function(e) {{
    if (!dragging || !e.touches.length) return;
    setHeight(e.touches[0].clientY);
    e.preventDefault();
  }}, {{ passive: false }});

  window.addEventListener('touchend', function() {{ dragging = false; }});

  divider.addEventListener('mousedown', function(e) {{
    dragging = true;
    e.preventDefault();
  }});
  window.addEventListener('mousemove', function(e) {{
    if (!dragging) return;
    setHeight(e.clientY);
  }});
  window.addEventListener('mouseup', function() {{ dragging = false; }});
}})();
</script>
</body>
</html>"""


@app.get("/health")
async def health() -> dict[str, str]:
    default_out = (os.getenv("OUTPUT_FORMAT") or settings.output_format).strip().lower()
    ocr_label = "cloud-vision" if settings.ocr_engine in {"vision", "cloud-vision", "google-vision"} else "local-rapidocr"
    return {
        "status": "ok",
        "ocr": ocr_label,
        "translator": "gemini-text-only",
        "model": settings.gemini_model,
        "output": default_out,
        "mode": settings.default_mode,
    }


@app.post("/context/clear")
async def clear_context(
    x_access_token: str | None = Header(default=None),
    token: str | None = Query(default=None),
) -> dict[str, str]:
    _verify_auth(x_access_token, token)
    if _translator is not None:
        _translator.memory.clear()
    _response_cache.clear()
    return {"status": "cleared"}


@app.post("/translate")
async def translate_screenshot(
    request: Request,
    mode: str = Query(default="", description="manga | social | auto"),
    lang: str = Query(default="", description="ja | ko"),
    context: bool = Query(default=True, description="Use rolling 5-page story context"),
    fmt: str = Query(default="", alias="format", description="split | text | json"),
    x_access_token: str | None = Header(default=None),
    token: str | None = Query(default=None),
) -> Response:
    _verify_auth(x_access_token, token)
    t0 = time.perf_counter()

    raw_bytes, client_ocr_text = await _extract_request_payload(request)
    effective_mode = (mode or settings.default_mode).lower()
    if effective_mode not in {"manga", "social", "auto"}:
        effective_mode = "manga"
    effective_lang = (lang or settings.default_lang).lower()

    default_out = (os.getenv("OUTPUT_FORMAT") or settings.output_format).strip().lower()
    out_fmt = (fmt or default_out).lower()
    if out_fmt == "html":
        out_fmt = "split"
    if out_fmt not in {"split", "text", "json"}:
        out_fmt = "split"
    if raw_bytes is None and out_fmt == "split":
        out_fmt = "text"

    # Prefer local RapidOCR whenever an image is provided (gives exact bubble coordinates + manga reading order!).
    # Fall back to client_ocr_text only when no image is sent.
    use_local_ocr = raw_bytes is not None
    ocr_prefix = "cloud-vision" if settings.ocr_engine in {"vision", "cloud-vision", "google-vision"} else "local-rapidocr"
    ocr_source = f"{ocr_prefix}-{effective_lang}" if use_local_ocr else "client-text"

    hasher = hashlib.sha256()
    if raw_bytes:
        hasher.update(raw_bytes)
    elif client_ocr_text:
        hasher.update(client_ocr_text.encode("utf-8"))
    cache_key = f"{hasher.hexdigest()}:{effective_mode}:{effective_lang}:{out_fmt}:{ocr_source}"
    cached = _cache_get(cache_key)
    if cached is not None:
        payload, media_type = cached
        return Response(
            content=payload,
            media_type=media_type,
            headers={"X-MangaLens-Cache": "HIT", "X-MangaLens-OCR": ocr_source},
        )

    cropped_image: Image.Image | None = None
    detected_lang = effective_lang
    try:
        if use_local_ocr:
            assert raw_bytes is not None
            image = _decode_image(raw_bytes)
            ocr = _get_ocr()
            cropped_image, bubbles, detected_lang = ocr.extract_bubbles(image, lang=effective_lang)
            ocr_source = f"{ocr_prefix}-{detected_lang}"
            ocr_block = format_bubbles_for_llm(bubbles)
            has_positions = True
        else:
            ocr_block = client_ocr_text
            has_positions = False

        translator = _get_translator()
        result = translator.translate_text(
            ocr_block=ocr_block,
            mode=effective_mode,
            use_context=context,
            has_positions=has_positions,
        )
    except Exception as exc:
        logger.exception("Local OCR or translation failed")
        if out_fmt == "split":
            err_html = (
                "<!DOCTYPE html><html><head><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<style>body{background:#141419;color:#f3f4f6;font-family:-apple-system,sans-serif;padding:20px;line-height:1.6}</style>"
                f"</head><body><h3>⚠️ 翻译请求暂未成功</h3><p>{html.escape(str(exc))}</p>"
                "<p style='color:#9ca3af'>请稍后重试。</p></body></html>"
            )
            return HTMLResponse(content=err_html, status_code=200)
        return PlainTextResponse(content=f"⚠️ 翻译请求暂未成功\n\n原因：{exc}", status_code=200)

    if out_fmt == "json":
        payload = result.model_dump_json(indent=2).encode("utf-8")
        media_type = "application/json; charset=utf-8"
    elif out_fmt == "text" or cropped_image is None:
        text_body = _format_dialogue_text(result.items)
        payload = text_body.encode("utf-8")
        media_type = "text/plain; charset=utf-8"
    else:
        html_body = _build_split_html(cropped_image, result.items)
        payload = html_body.encode("utf-8")
        media_type = "text/html; charset=utf-8"

    _cache_set(cache_key, (payload, media_type))

    elapsed = time.perf_counter() - t0
    logger.info(
        "Translated %d items (ocr=%s, model=%s, out=%s) in %.2fs",
        len(result.items),
        ocr_source,
        translator.last_used_model or settings.gemini_model,
        out_fmt,
        elapsed,
    )
    return Response(
        content=payload,
        media_type=media_type,
        headers={
            "X-MangaLens-Cache": "MISS",
            "X-MangaLens-OCR": ocr_source,
            "X-MangaLens-Items": str(len(result.items)),
            "X-MangaLens-Elapsed": f"{elapsed:.2f}s",
        },
    )


@app.post("/translate/json")
async def translate_screenshot_json(
    request: Request,
    mode: str = Query(default="", description="manga | social | auto"),
    lang: str = Query(default="", description="ja | ko"),
    context: bool = Query(default=True),
    x_access_token: str | None = Header(default=None),
    token: str | None = Query(default=None),
) -> JSONResponse:
    _verify_auth(x_access_token, token)
    raw_bytes, client_ocr_text = await _extract_request_payload(request)
    effective_mode = (mode or settings.default_mode).lower()
    effective_lang = (lang or settings.default_lang).lower()
    translator = _get_translator()
    if raw_bytes is not None:
        image = _decode_image(raw_bytes)
        _, bubbles, _ = _get_ocr().extract_bubbles(image, lang=effective_lang)
        ocr_block = format_bubbles_for_llm(bubbles)
        result = translator.translate_text(ocr_block, mode=effective_mode, use_context=context, has_positions=True)
    else:
        result = translator.translate_text(client_ocr_text, mode=effective_mode, use_context=context, has_positions=False)
    return JSONResponse(content=result.model_dump())
