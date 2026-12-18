from __future__ import annotations

import json
import logging
import re
import time
from collections import deque

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, Field

from app.config import load_glossary, settings

logger = logging.getLogger("mangalens.translator")


class DialogueItem(BaseModel):
    original: str = Field(description="Cleaned original Japanese/Korean/English dialogue text of this bubble.")
    translated: str = Field(description="Natural, idiomatic Simplified Chinese translation.")


class TextTranslationResponse(BaseModel):
    items: list[DialogueItem] = Field(description="Ordered list of translated dialogue bubbles/paragraphs.")
    page_summary: str = Field(
        description="One short Chinese sentence summarizing the dialogue/scene on this page for next-page continuity."
    )


class ContextMemory:
    """In-memory rolling context of the last N translated pages (no disk persistence)."""

    def __init__(self, max_pages: int = 5) -> None:
        self._history: deque[str] = deque(maxlen=max(0, max_pages))

    def add(self, summary: str) -> None:
        text = summary.strip()
        if text and self._history.maxlen:
            self._history.append(text)

    def format_prompt_block(self) -> str:
        if not self._history:
            return ""
        lines = [f"- 第 {i} 页前情: {item}" for i, item in enumerate(self._history, start=1)]
        return "\n".join(lines)

    def clear(self) -> None:
        self._history.clear()


def _extract_json_text(raw: str) -> str:
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.DOTALL)
    if fence:
        return fence.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1]
    return text


def _build_text_prompt(ocr_block: str, mode: str, context_block: str, has_positions: bool) -> str:
    terms, style_notes = load_glossary(settings.glossary_path)
    glossary_lines = "\n".join(f"- {src} -> {dst}" for src, dst in terms.items())
    style_lines = "\n".join(f"- {note}" for note in style_notes)

    if has_positions:
        source_desc = (
            "下面是由开源 OCR 在本地内存提取的漫画气泡纯文字列表，每条附带了该气泡在画面中的位置坐标（X 越大越靠右，Y 越大越靠下），"
            "并已按日漫「先上下分镜、同排从右往左、同列从上往下」做过初排。"
        )
    else:
        source_desc = "下面是由手机本地 OCR 提取的漫画/推文纯文字（可能存在竖排左右列颠倒或杂字）。"

    parts = [
        "你是一名精通日/韩/英二次元同人漫画的资深汉化翻译。",
        source_desc,
        "",
        "【整理、排序与翻译要求】",
        "1. 剔除无意义杂字：过滤掉手机时间/电量/信号、X 界面按钮文字（如『发布你的回复』）、孤立乱码和无语义小拟声词。",
        "2. 修正轻微 OCR 误识别：根据日语/韩语语义自动纠正明显的形近字误认（如片假名 シ/ツ、ソ/ン、口/ロ 等），并在 original 中保留还原后的准确原文（尤其是前两个字务必准确，方便读者一眼对上原漫画气泡）。",
        "3. 精排阅读顺序：结合每个气泡的 (X%, Y%) 位置坐标和对话逻辑（先问后答、情绪递进），确认最终的日漫阅读顺序；如果相邻两个碎气泡明显属于同一句台词可合并，但不同气泡请保持各自独立条目。",
        "4. 译文自然口语化、贴合角色语气；如果整段没有需要翻译的外语台词，返回空列表 items=[]。",
    ]

    if mode == "social":
        parts.append("5. 当前为社媒模式：重点保留推文正文与引用内容。")

    if glossary_lines:
        parts.extend(["", "【专属词库（必须严格遵守）】", glossary_lines])

    if style_lines:
        parts.extend(["", "【翻译风格要求】", style_lines])

    if context_block:
        parts.extend(["", "【前几页剧情上下文（保持称呼和剧情连贯）】", context_block])

    parts.extend(["", "【待翻译纯文本】", ocr_block.strip()])
    return "\n".join(parts)


class GeminiTextTranslator:
    """Pure-text Gemini translator: NEVER sends any image bytes to any AI API."""

    def __init__(self) -> None:
        if not settings.gemini_api_key:
            raise RuntimeError("GEMINI_API_KEY environment variable is not set.")
        self._client = genai.Client(api_key=settings.gemini_api_key)
        self.memory = ContextMemory(max_pages=settings.context_window)
        self._unavailable_models: set[str] = set()
        self._preferred_model: str | None = None
        self.last_used_model: str = ""

    def _candidate_models(self) -> list[str]:
        ordered: list[str] = []
        if self._preferred_model and self._preferred_model not in self._unavailable_models:
            ordered.append(self._preferred_model)
        for m in [settings.gemini_model, *settings.fallback_models]:
            if m and m not in self._unavailable_models and m not in ordered:
                ordered.append(m)
        return ordered or [settings.gemini_model]

    def translate_text(
        self,
        ocr_block: str,
        mode: str = "manga",
        use_context: bool = True,
        has_positions: bool = True,
    ) -> TextTranslationResponse:
        clean_input = (ocr_block or "").strip()
        if not clean_input:
            return TextTranslationResponse(items=[], page_summary="")

        context_block = self.memory.format_prompt_block() if use_context else ""
        prompt = _build_text_prompt(clean_input, mode=mode, context_block=context_block, has_positions=has_positions)

        candidates = self._candidate_models()
        last_exc: Exception | None = None

        for attempt_round in range(3):
            for model_name in list(candidates):
                if model_name in self._unavailable_models:
                    continue
                try:
                    resp = self._client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            response_schema=TextTranslationResponse,
                            temperature=0.2,
                        ),
                    )
                    self._preferred_model = model_name
                    self.last_used_model = model_name
                    logger.info("Gemini text-only call succeeded with model=%s", model_name)

                    if resp.parsed is not None and isinstance(resp.parsed, TextTranslationResponse):
                        result = resp.parsed
                    else:
                        raw_text = _extract_json_text(resp.text or "")
                        if not raw_text:
                            result = TextTranslationResponse(items=[], page_summary="")
                        else:
                            result = TextTranslationResponse.model_validate(json.loads(raw_text))

                    result.items = [it for it in result.items if it.translated.strip()]
                    if use_context and result.page_summary:
                        self.memory.add(result.page_summary)
                    return result
                except genai_errors.ClientError as exc:
                    last_exc = exc
                    code = getattr(exc, "code", 0) or 0
                    msg = str(exc)
                    if code == 404 or "NOT_FOUND" in msg or "no longer available" in msg:
                        logger.warning("Gemini model %s returned 404; skipping.", model_name)
                        self._unavailable_models.add(model_name)
                        continue
                    if code == 429 or "RESOURCE_EXHAUSTED" in msg:
                        logger.warning("Gemini model %s hit 429; trying next fallback.", model_name)
                        time.sleep(0.6)
                        continue
                    raise
                except genai_errors.ServerError as exc:
                    last_exc = exc
                    logger.warning(
                        "Gemini model %s hit ServerError (%s) on round %d; failing over...",
                        model_name,
                        getattr(exc, "code", "5xx"),
                        attempt_round + 1,
                    )
                    time.sleep(0.8 * (attempt_round + 1))
                    continue

        if last_exc is not None:
            raise last_exc
        raise RuntimeError("No available Gemini model succeeded.")
