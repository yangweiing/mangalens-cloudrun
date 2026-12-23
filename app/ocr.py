from __future__ import annotations

import base64
import io
import logging
import re
import time
from collections import defaultdict
from dataclasses import dataclass

import httpx
import numpy as np
from PIL import Image
from rapidocr import LangRec, RapidOCR

logger = logging.getLogger("mangalens.ocr")


@dataclass
class OcrBox:
    x1: float  # 0..1000 normalized
    y1: float
    x2: float
    y2: float
    text: str
    score: float

    @property
    def w(self) -> float:
        return max(1.0, self.x2 - self.x1)

    @property
    def h(self) -> float:
        return max(1.0, self.y2 - self.y1)

    @property
    def cx(self) -> float:
        return (self.x1 + self.x2) / 2.0

    @property
    def cy(self) -> float:
        return (self.y1 + self.y2) / 2.0

    @property
    def is_vertical(self) -> bool:
        return self.h > self.w * 1.15


@dataclass
class OcrBubble:
    x1: float
    y1: float
    x2: float
    y2: float
    text: str
    is_vertical: bool

    @property
    def cx(self) -> float:
        return (self.x1 + self.x2) / 2.0

    @property
    def cy(self) -> float:
        return (self.y1 + self.y2) / 2.0

    @property
    def w(self) -> float:
        return max(1.0, self.x2 - self.x1)

    @property
    def h(self) -> float:
        return max(1.0, self.y2 - self.y1)

    @property
    def position_label(self) -> str:
        col = "左" if self.cx < 333 else ("中" if self.cx < 667 else "右")
        row = "上" if self.cy < 333 else ("中" if self.cy < 667 else "下")
        if col == "中" and row == "中":
            return "正中"
        return f"{col}{row}"


def crop_black_bars(image: Image.Image) -> Image.Image:
    """Trim pure-black X app top status bar and bottom reply bar before OCR & split preview."""
    rgb = image.convert("RGB")
    arr = np.asarray(rgb)
    h, w = arr.shape[:2]
    if h < 200:
        return rgb

    row_mean = arr.mean(axis=(1, 2))
    non_black = np.where(row_mean > 22)[0]
    if len(non_black) == 0:
        return rgb

    top_y = int(non_black[0])
    bot_y = int(non_black[-1])

    # Jump past iPhone status bar (top 0..8%) + black gap to actual manga top edge
    search_limit = int(h * 0.25)
    dark_rows_top = np.where(row_mean[:search_limit] < 16)[0]
    if len(dark_rows_top) > 10:
        last_dark_top = int(dark_rows_top[-1])
        bright_after = np.where(row_mean[last_dark_top:] > 28)[0]
        if len(bright_after) > 0:
            candidate_top = last_dark_top + int(bright_after[0])
            if candidate_top < int(h * 0.30):
                top_y = candidate_top

    # Jump past bottom X action/reply bar if separated by a dark gap
    bot_search_start = int(h * 0.68)
    dark_rows_bot = np.where(row_mean[bot_search_start:] < 16)[0]
    if len(dark_rows_bot) > 10:
        first_dark_bot = bot_search_start + int(dark_rows_bot[0])
        if first_dark_bot - top_y >= int(h * 0.35):
            bot_y = first_dark_bot

    top_y = max(0, top_y - 4)
    bot_y = min(h, bot_y + 4)
    if (bot_y - top_y) >= int(h * 0.35):
        return rgb.crop((0, top_y, w, bot_y))
    return rgb


def _should_merge(a: OcrBox, b: OcrBox) -> bool:
    """Decide whether two adjacent OCR line boxes belong to the same manga speech bubble."""
    # Vertical manga columns side-by-side inside one speech bubble
    if a.is_vertical and b.is_vertical:
        y_overlap = min(a.y2, b.y2) - max(a.y1, b.y1)
        min_h = min(a.h, b.h)
        horiz_gap = max(a.x1 - b.x2, b.x1 - a.x2, 0.0)
        avg_w = (a.w + b.w) / 2.0
        # Side-by-side columns in the same bubble
        if y_overlap > -0.25 * min_h and horiz_gap <= max(avg_w * 1.35, 22.0):
            # Avoid merging two completely different-height columns across panels
            if max(a.h, b.h) <= min_h * 2.8:
                return True
        # Two vertical fragments of the exact same column (stacked)
        x_overlap = min(a.x2, b.x2) - max(a.x1, b.x1)
        vert_gap = max(a.y1 - b.y2, b.y1 - a.y2, 0.0)
        if x_overlap > 0.35 * min(a.w, b.w) and vert_gap <= max(avg_w * 1.2, 18.0):
            return True
        return False

    # Horizontal text lines stacked inside one bubble or tweet paragraph
    if (not a.is_vertical) and (not b.is_vertical):
        x_overlap = min(a.x2, b.x2) - max(a.x1, b.x1)
        min_w = min(a.w, b.w)
        vert_gap = max(a.y1 - b.y2, b.y1 - a.y2, 0.0)
        avg_h = (a.h + b.h) / 2.0
        if x_overlap > -0.2 * min_w and vert_gap <= max(avg_h * 1.15, 20.0):
            return True
        return False

    # One tiny single-char box (e.g. "？" or "♡") right next to a vertical column
    horiz_gap = max(a.x1 - b.x2, b.x1 - a.x2, 0.0)
    vert_gap = max(a.y1 - b.y2, b.y1 - a.y2, 0.0)
    smaller = min(a.w, a.h, b.w, b.h)
    if horiz_gap <= max(smaller * 1.1, 16.0) and vert_gap <= max(smaller * 1.1, 16.0):
        return True
    return False


def _cluster_into_bubbles(boxes: list[OcrBox]) -> list[OcrBubble]:
    n = len(boxes)
    if n == 0:
        return []

    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[ri] = rj

    for i in range(n):
        for j in range(i + 1, n):
            if _should_merge(boxes[i], boxes[j]):
                union(i, j)

    groups: dict[int, list[OcrBox]] = defaultdict(list)
    for i, box in enumerate(boxes):
        groups[find(i)].append(box)

    bubbles: list[OcrBubble] = []
    for members in groups.values():
        vert_count = sum(1 for m in members if m.is_vertical)
        is_vert = vert_count >= len(members) / 2.0

        if is_vert:
            # Inside a Japanese vertical bubble: right-to-left columns, top-to-bottom within same column
            avg_col_w = sum(m.w for m in members) / len(members)
            col_tol = max(avg_col_w * 0.55, 10.0)
            # Group into columns by X center
            members_by_x = sorted(members, key=lambda m: -m.cx)
            cols: list[list[OcrBox]] = []
            for m in members_by_x:
                placed = False
                for col in cols:
                    col_cx = sum(c.cx for c in col) / len(col)
                    if abs(m.cx - col_cx) <= col_tol:
                        col.append(m)
                        placed = True
                        break
                if not placed:
                    cols.append([m])
            cols.sort(key=lambda col: -(sum(c.cx for c in col) / len(col)))
            ordered_texts: list[str] = []
            for col in cols:
                col.sort(key=lambda c: c.cy)
                ordered_texts.append("".join(c.text for c in col))
            merged_text = "".join(ordered_texts)
        else:
            # Horizontal text: top-to-bottom, left-to-right
            members.sort(key=lambda m: (round(m.cy / 15.0), m.cx))
            merged_text = " ".join(m.text for m in members)

        bubbles.append(
            OcrBubble(
                x1=min(m.x1 for m in members),
                y1=min(m.y1 for m in members),
                x2=max(m.x2 for m in members),
                y2=max(m.y2 for m in members),
                text=merged_text.strip(),
                is_vertical=is_vert,
            )
        )

    return [b for b in bubbles if b.text]


def _sort_manga_reading_order(bubbles: list[OcrBubble], right_to_left: bool = True) -> list[OcrBubble]:
    """
    Sort bubbles combining top-to-bottom panel flow AND horizontal reading direction
    (right-to-left for Japanese manga; left-to-right for Korean/English).
    """
    n = len(bubbles)
    if n <= 1:
        return bubbles

    adj: list[set[int]] = [set() for _ in range(n)]
    indeg = [0] * n

    for i in range(n):
        a = bubbles[i]
        for j in range(i + 1, n):
            b = bubbles[j]
            # Clear vertical separation (different horizontal panel tiers)
            if a.y2 <= b.y1 + 20.0:
                adj[i].add(j)
                indeg[j] += 1
            elif b.y2 <= a.y1 + 20.0:
                adj[j].add(i)
                indeg[i] += 1
            else:
                # Same horizontal band (Y overlaps)
                x_overlap = min(a.x2, b.x2) - max(a.x1, b.x1)
                min_w = min(a.w, b.w)
                if x_overlap > 0.25 * min_w:
                    # Stacked vertically in the same column -> top first
                    if a.cy <= b.cy:
                        adj[i].add(j)
                        indeg[j] += 1
                    else:
                        adj[j].add(i)
                        indeg[i] += 1
                else:
                    # Side-by-side -> right first for Japanese, left first for Korean
                    a_first = (a.cx >= b.cx) if right_to_left else (a.cx <= b.cx)
                    if a_first:
                        adj[i].add(j)
                        indeg[j] += 1
                    else:
                        adj[j].add(i)
                        indeg[i] += 1

    # Priority key when multiple nodes have indegree 0
    def _priority(idx: int) -> tuple[float, float]:
        b = bubbles[idx]
        x_key = -b.cx if right_to_left else b.cx
        return (round(b.y1 / 160.0), x_key)

    remaining = set(range(n))
    result_indices: list[int] = []

    while remaining:
        ready = [idx for idx in remaining if indeg[idx] == 0]
        if ready:
            pick = min(ready, key=_priority)
        else:
            # Break any rare geometric cycle gracefully using top-right priority
            pick = min(remaining, key=_priority)
        remaining.remove(pick)
        result_indices.append(pick)
        for nxt in adj[pick]:
            if nxt in remaining:
                indeg[nxt] = max(0, indeg[nxt] - 1)

    return [bubbles[i] for i in result_indices]


class LocalMangaOCR:
    """Runs 100% locally inside the Cloud Run container (zero images ever sent to external AI)."""

    def __init__(self) -> None:
        self._engines: dict[str, RapidOCR] = {}

    def _get_engine(self, lang: str = "ja") -> RapidOCR:
        key = lang.lower()
        if key not in self._engines:
            lang_enum = LangRec.KOREAN if key in {"ko", "kr", "korean"} else LangRec.JAPAN
            logger.info("Initializing RapidOCR local engine (lang=%s)...", lang_enum)
            self._engines[key] = RapidOCR(
                params={
                    "Rec.lang_type": lang_enum,
                    "Det.thresh": 0.25,
                    "Det.box_thresh": 0.32,
                    "Det.unclip_ratio": 1.8,
                }
            )
        return self._engines[key]

    def _run_engine(self, img_np: np.ndarray, img_w: int, img_h: int, lang_key: str) -> tuple[list[OcrBox], float]:
        engine = self._get_engine(lang_key)
        res = engine(img_np)

        raw_boxes: list[OcrBox] = []
        boxes = getattr(res, "boxes", None)
        txts = getattr(res, "txts", None)
        scores = getattr(res, "scores", None)

        if boxes is not None and txts is not None:
            score_list = list(scores) if scores is not None else [1.0] * len(txts)
            for poly, txt, sc in zip(boxes, txts, score_list):
                clean_txt = str(txt or "").strip()
                conf = float(sc) if sc is not None else 1.0
                if not clean_txt or conf < 0.25:
                    continue
                pts = np.asarray(poly, dtype=np.float32)
                x1 = float(np.min(pts[:, 0])) * 1000.0 / float(img_w)
                y1 = float(np.min(pts[:, 1])) * 1000.0 / float(img_h)
                x2 = float(np.max(pts[:, 0])) * 1000.0 / float(img_w)
                y2 = float(np.max(pts[:, 1])) * 1000.0 / float(img_h)
                raw_boxes.append(OcrBox(x1=x1, y1=y1, x2=x2, y2=y2, text=clean_txt, score=conf))

        avg_score = (sum(b.score for b in raw_boxes) / len(raw_boxes)) if raw_boxes else 0.0
        return raw_boxes, avg_score

    def extract_bubbles(self, image: Image.Image, lang: str = "auto") -> tuple[Image.Image, list[OcrBubble], str]:
        full_img = image.convert("RGB")

        # Downscale a temporary copy for fast CPU OCR (<=1280px long edge) while keeping `full_img` crisp for preview
        ocr_img = full_img
        cw, ch = ocr_img.size
        longest = max(cw, ch)
        if longest > 1280:
            scale = 1280.0 / float(longest)
            ocr_img = ocr_img.resize((max(1, int(cw * scale)), max(1, int(ch * scale))), Image.Resampling.LANCZOS)

        img_w, img_h = ocr_img.size
        img_np = np.array(ocr_img)
        req_lang = (lang or "auto").strip().lower()

        if req_lang in {"ko", "kr", "korean"}:
            detected_lang = "ko"
            raw_boxes, _ = self._run_engine(img_np, img_w, img_h, "ko")
        elif req_lang in {"ja", "jp", "japanese"}:
            detected_lang = "ja"
            raw_boxes, _ = self._run_engine(img_np, img_w, img_h, "ja")
        else:
            # Smart auto-detect: run Japanese first (0 overhead for Japanese manga);
            # if few/no Japanese kana or low confidence, also test Korean and pick the better match.
            ja_boxes, ja_avg = self._run_engine(img_np, img_w, img_h, "ja")
            ja_joined = "".join(b.text for b in ja_boxes)
            kana_count = len(re.findall(r"[\u3040-\u309F\u30A0-\u30FF]", ja_joined))

            if kana_count >= 3 and ja_avg >= 0.68:
                detected_lang = "ja"
                raw_boxes = ja_boxes
            else:
                ko_boxes, ko_avg = self._run_engine(img_np, img_w, img_h, "ko")
                ko_joined = "".join(b.text for b in ko_boxes)
                hangul_count = len(re.findall(r"[\uAC00-\uD7A3]", ko_joined))

                if hangul_count >= 2 and (hangul_count > kana_count or ko_avg > ja_avg + 0.05):
                    detected_lang = "ko"
                    raw_boxes = ko_boxes
                else:
                    detected_lang = "ja"
                    raw_boxes = ja_boxes
                logger.info(
                    "Auto-OCR language check: kana=%d (avg=%.2f), hangul=%d (avg=%.2f) -> picked %s",
                    kana_count,
                    ja_avg,
                    hangul_count,
                    ko_avg,
                    detected_lang,
                )

        bubbles = _cluster_into_bubbles(raw_boxes)
        is_rtl = detected_lang == "ja"
        ordered = _sort_manga_reading_order(bubbles, right_to_left=is_rtl)
        logger.info("Local OCR extracted %d lines -> %d ordered bubbles (lang=%s)", len(raw_boxes), len(ordered), detected_lang)
        return full_img, ordered, detected_lang


class CloudVisionOCR:
    """
    Google Cloud Vision DOCUMENT_TEXT_DETECTION OCR (enterprise traditional OCR, not generative AI).
    Uses Cloud Run's built-in metadata server token (no extra API key needed).
    """

    METADATA_TOKEN_URL = (
        "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
    )
    VISION_ANNOTATE_URL = "https://vision.googleapis.com/v1/images:annotate"

    def __init__(self) -> None:
        self._token: str = ""
        self._token_expiry: float = 0.0

    def _get_access_token(self) -> str:
        now = time.time()
        if self._token and now < self._token_expiry - 60:
            return self._token
        resp = httpx.get(
            self.METADATA_TOKEN_URL,
            headers={"Metadata-Flavor": "Google"},
            timeout=5.0,
        )
        resp.raise_for_status()
        data = resp.json()
        self._token = str(data["access_token"])
        self._token_expiry = now + float(data.get("expires_in", 300))
        return self._token

    def extract_bubbles(self, image: Image.Image, lang: str = "ja") -> tuple[Image.Image, list[OcrBubble], str]:
        full_img = image.convert("RGB")
        img_w, img_h = full_img.size

        # Compress slightly for ultra-fast Vision upload while keeping text razor sharp
        ocr_img = full_img
        longest = max(img_w, img_h)
        if longest > 1600:
            scale = 1600.0 / float(longest)
            ocr_img = ocr_img.resize((max(1, int(img_w * scale)), max(1, int(img_h * scale))), Image.Resampling.LANCZOS)
        ow, oh = ocr_img.size

        buf = io.BytesIO()
        ocr_img.save(buf, format="JPEG", quality=88, optimize=True)
        img_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

        token = self._get_access_token()
        payload = {
            "requests": [
                {
                    "image": {"content": img_b64},
                    "features": [{"type": "DOCUMENT_TEXT_DETECTION"}],
                    "imageContext": {"languageHints": ["ja", "ko", "en"]},
                }
            ]
        }

        resp = httpx.post(
            self.VISION_ANNOTATE_URL,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json=payload,
            timeout=20.0,
        )
        resp.raise_for_status()
        data = resp.json()

        responses = data.get("responses") or []
        if not responses:
            return full_img, [], "ja"
        first = responses[0]
        if "error" in first:
            raise RuntimeError(f"Cloud Vision API error: {first['error']}")

        fta = first.get("fullTextAnnotation") or {}
        pages = fta.get("pages") or []
        bubbles: list[OcrBubble] = []

        for page in pages:
            for block in page.get("blocks") or []:
                for para in block.get("paragraphs") or []:
                    words_text: list[str] = []
                    for word in para.get("words") or []:
                        syms = "".join(str(s.get("text", "")) for s in (word.get("symbols") or []))
                        if syms:
                            words_text.append(syms)
                    text = "".join(words_text).strip()
                    if not text:
                        continue

                    verts = (para.get("boundingBox") or {}).get("vertices") or []
                    xs = [float(v.get("x", 0)) for v in verts]
                    ys = [float(v.get("y", 0)) for v in verts]
                    if not xs or not ys:
                        continue
                    x1 = max(0.0, min(1000.0, min(xs) * 1000.0 / float(ow)))
                    y1 = max(0.0, min(1000.0, min(ys) * 1000.0 / float(oh)))
                    x2 = max(x1 + 1.0, min(1000.0, max(xs) * 1000.0 / float(ow)))
                    y2 = max(y1 + 1.0, min(1000.0, max(ys) * 1000.0 / float(oh)))
                    is_vert = (y2 - y1) > (x2 - x1) * 1.15
                    bubbles.append(OcrBubble(x1=x1, y1=y1, x2=x2, y2=y2, text=text, is_vertical=is_vert))

        joined = "".join(b.text for b in bubbles)
        hangul_cnt = len(re.findall(r"[\uAC00-\uD7A3]", joined))
        kana_cnt = len(re.findall(r"[\u3040-\u309F\u30A0-\u30FF]", joined))
        req = (lang or "ja").strip().lower()
        if req in {"ko", "kr", "korean"} or (hangul_cnt >= 2 and hangul_cnt > kana_cnt):
            detected_lang = "ko"
        else:
            detected_lang = "ja"

        ordered = _sort_manga_reading_order(bubbles, right_to_left=(detected_lang == "ja"))
        logger.info("Cloud Vision OCR extracted %d bubbles (lang=%s)", len(ordered), detected_lang)
        return full_img, ordered, detected_lang


def format_bubbles_for_llm(bubbles: list[OcrBubble]) -> str:
    """Serialize ordered bubbles + numeric positions as plain text for Gemini (ZERO images)."""
    lines: list[str] = []
    for idx, b in enumerate(bubbles, start=1):
        cx_pct = int(round(b.cx / 10.0))
        cy_pct = int(round(b.cy / 10.0))
        orient = "竖排" if b.is_vertical else "横排"
        lines.append(f"[气泡{idx} | 位置:{b.position_label} X:{cx_pct}% Y:{cy_pct}% | {orient}] {b.text}")
    return "\n".join(lines)
