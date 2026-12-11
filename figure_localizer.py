"""Translate text inside PDF figures with OCR-aligned overlays and QA gates.

DeepSeek proposes translations; Tesseract supplies the actual text bounds.
The model's approximate boxes are never used to erase the source image. Any
unmatched, unreadable, or non-fitting label is reported for manual review.
"""

from __future__ import annotations

import base64
import csv
import io
import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image


MODEL = os.environ.get("DEEPSEEK_TRANSLATION_MODEL", "deepseek-flash")
API_URL = "https://api.deepseek.com/chat/completions"


@dataclass(frozen=True)
class OCRLine:
    text: str
    box: tuple[int, int, int, int]
    confidence: float


@dataclass(frozen=True)
class FigureIssue:
    page: int
    image: int
    reason: str


@dataclass(frozen=True)
class FigureResult:
    pdf_path: Path
    translated_labels: int
    issues: tuple[FigureIssue, ...]

    @property
    def needs_review(self) -> bool:
        return bool(self.issues)


def _normalized(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def _is_acronym_or_number(value: str) -> bool:
    compact = value.strip()
    return not re.search(r"[A-Za-z]", compact) or bool(re.fullmatch(r"[A-Z]{2,6}", compact))


def _ocr_lines(image_data: bytes) -> list[OCRLine]:
    try:
        result = subprocess.run(
            ["tesseract", "stdin", "stdout", "--psm", "12", "-l", "eng", "tsv"],
            input=image_data,
            capture_output=True,
            timeout=90,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("图中文字定位组件不可用。") from exc
    if result.returncode:
        raise RuntimeError("图中文字定位失败。")
    groups: dict[tuple[str, str, str], list[dict[str, str]]] = {}
    decoded = result.stdout.decode("utf-8", errors="replace")
    for item in csv.DictReader(io.StringIO(decoded), delimiter="\t"):
        if item.get("level") != "5" or not item.get("text", "").strip():
            continue
        group_key = (item["block_num"], item["par_num"], item["line_num"])
        groups.setdefault(group_key, []).append(item)
    lines: list[OCRLine] = []
    for words in groups.values():
        text = " ".join(word["text"].strip() for word in words)
        x0 = min(int(word["left"]) for word in words)
        y0 = min(int(word["top"]) for word in words)
        x1 = max(int(word["left"]) + int(word["width"]) for word in words)
        y1 = max(int(word["top"]) + int(word["height"]) for word in words)
        confidence = sum(float(word["conf"]) for word in words) / len(words)
        lines.append(OCRLine(text, (x0, y0, x1, y1), confidence))
    return lines


def _png_bytes(raw: bytes) -> tuple[bytes, int, int, Image.Image]:
    with Image.open(io.BytesIO(raw)) as source:
        source.load()
        image = source.convert("RGB")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue(), image.width, image.height, image


def _vision_labels(png: bytes, key: str) -> list[dict[str, object]]:
    prompt = (
        "Read the English text labels inside this scientific figure, including axis titles, "
        "legends and callouts. Return JSON only: "
        '{"labels":[{"source":"exact English label","zh":"concise accurate Simplified Chinese label",'
        '"box":[x1,y1,x2,y2]}]}. '
        "Coordinates are normalized from 0 to 1000 over the entire image. "
        "Do not list numeric tick marks. Keep standard uppercase abbreviations such as HIC unchanged. "
        "For long axis titles, make the Chinese concise but retain every date, quantity and condition. "
        "Do not invent or alter scientific data."
    )
    payload = {
        "model": MODEL,
        "thinking": {"type": "disabled"},
        "max_tokens": 2500,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode("ascii"), "detail": "original"}},
        ]}],
    }
    request = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            data = json.load(response)
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError("图中文字翻译接口暂时不可用。") from exc
    if data.get("choices", [{}])[0].get("finish_reason") != "stop":
        raise RuntimeError("图中文字翻译未完整生成。")
    content = data["choices"][0]["message"].get("content") or ""
    try:
        labels = json.loads(content).get("labels", [])
    except (TypeError, ValueError) as exc:
        raise RuntimeError("图中文字翻译结果无法读取。") from exc
    return labels if isinstance(labels, list) else []


def _match_line(proposal: dict[str, object], lines: list[OCRLine], width: int, height: int, used: set[int]) -> int | None:
    source = _normalized(str(proposal.get("source", "")))
    box = proposal.get("box")
    if not source or not isinstance(box, list) or len(box) != 4:
        return None
    try:
        center_x = (float(box[0]) + float(box[2])) * width / 2000
        center_y = (float(box[1]) + float(box[3])) * height / 2000
    except (TypeError, ValueError):
        return None
    best: tuple[float, int] | None = None
    for index, line in enumerate(lines):
        if index in used or line.confidence < 45:
            continue
        similarity = SequenceMatcher(None, source, _normalized(line.text)).ratio()
        if similarity < (0.90 if len(source) <= 5 else 0.72):
            continue
        x0, y0, x1, y1 = line.box
        distance = ((center_x - (x0 + x1) / 2) / width) ** 2 + ((center_y - (y0 + y1) / 2) / height) ** 2
        score = similarity - min(distance, 1.0) * 0.25
        if best is None or score > best[0]:
            best = (score, index)
    return best[1] if best else None


def _target_rect(image_rect: pymupdf.Rect, box: tuple[int, int, int, int], width: int, height: int,
                 vertical: bool, other_lines: list[OCRLine]) -> tuple[pymupdf.Rect, tuple[int, int, int, int]]:
    x0, y0, x1, y1 = box
    if vertical:
        # Use the exact OCR word union, then widen into verified whitespace.
        # Neighbouring OCR boxes set a hard stop before numeric tick labels.
        left_bound, right_bound = 0, width
        for other in other_lines:
            ox0, oy0, ox1, oy1 = other.box
            if other.box == box or oy1 <= y0 or oy0 >= y1:
                continue
            if ox1 <= x0:
                left_bound = max(left_bound, ox1 + 2)
            elif ox0 >= x1:
                right_bound = min(right_bound, ox0 - 2)
        desired = max(x1 - x0 + 4, round(9.5 * width / image_rect.width))
        left, right = max(left_bound, x0 - 2), min(right_bound, x1 + 2)
        extra = max(0, desired - (right - left))
        half = extra // 2
        left = max(left_bound, left - half)
        right = min(right_bound, right + (extra - half))
        if right - left < desired:
            left = max(left_bound, right - desired)
        if right - left < desired:
            right = min(right_bound, left + desired)
        x0, x1 = left, right
        y0, y1 = max(0, y0 - 2), min(height, y1 + 2)
    else:
        x0, y0 = max(0, x0 - 2), max(0, y0 - 3)
        x1, y1 = min(width, x1 + 2), min(height, y1 + 3)
    rect = pymupdf.Rect(
        image_rect.x0 + x0 * image_rect.width / width,
        image_rect.y0 + y0 * image_rect.height / height,
        image_rect.x0 + x1 * image_rect.width / width,
        image_rect.y0 + y1 * image_rect.height / height,
    )
    return rect, (x0, y0, x1, y1)


def _font_size(text: str, rect: pymupdf.Rect, vertical: bool) -> float | None:
    # PyMuPDF's textbox layout needs more room than simple glyph-width sums.
    # Dry-run the actual renderer so a white erasure is never applied before
    # knowing that the translated label fits.
    for size in (8.0, 7.5, 7.0, 6.5, 6.0):
        draft = pymupdf.open()
        try:
            page = draft.new_page(width=max(600, rect.x1 + 10), height=max(900, rect.y1 + 10))
            fit = page.insert_textbox(rect, text, fontname="china-s", fontsize=size,
                                      rotate=90 if vertical else 0)
        finally:
            draft.close()
        if fit >= 0:
            return size
    return None


def _white_background(image: Image.Image, original_box: tuple[int, int, int, int],
                      expanded_box: tuple[int, int, int, int], vertical: bool) -> bool:
    x0, y0, x1, y1 = original_box
    ex0, ey0, ex1, ey1 = expanded_box
    if vertical:
        samples = [(ex0, y0, x0, y1), (x1, y0, ex1, y1)]
    else:
        samples = [(x0, ey0, x1, y0), (x0, y1, x1, ey1)]
    ratios = []
    for sample in samples:
        pixels = list(image.crop(sample).get_flattened_data())
        if pixels:
            ratios.append(sum(min(pixel) >= 225 for pixel in pixels) / len(pixels))
    return bool(ratios) and min(ratios) >= 0.85


def _verify_figure(source_page: pymupdf.Page, target_page: pymupdf.Page,
                   source_rect: pymupdf.Rect, target_rect: pymupdf.Rect,
                   image_width: int, overlays: list[tuple[str, tuple[int, int, int, int]]]) -> list[str]:
    """Check for residual source labels and changes outside edited regions."""
    if not overlays:
        return []
    if any(abs(a - b) > 0.5 for a, b in zip(source_rect, target_rect)):
        return ["图表在译文中移动，自动比对位置失败。"]
    scale = min(image_width, 2500) / source_rect.width
    matrix = pymupdf.Matrix(scale, scale)
    original = source_page.get_pixmap(matrix=matrix, clip=source_rect, alpha=False)
    translated = target_page.get_pixmap(matrix=matrix, clip=target_rect, alpha=False)
    if (original.width, original.height) != (translated.width, translated.height):
        return ["图表渲染尺寸不同，无法核对数据区。"]
    before = np.frombuffer(original.samples, dtype=np.uint8).reshape(original.height, original.width, 3)
    after = np.frombuffer(translated.samples, dtype=np.uint8).reshape(translated.height, translated.width, 3)
    mask = np.zeros((original.height, original.width), dtype=bool)
    ratio = translated.width / image_width
    for _, (x0, y0, x1, y1) in overlays:
        left, top = max(0, round(x0 * ratio) - 5), max(0, round(y0 * ratio) - 5)
        right, bottom = min(original.width, round(x1 * ratio) + 5), min(original.height, round(y1 * ratio) + 5)
        mask[top:bottom, left:right] = True
    outside = np.any(np.abs(before.astype(np.int16) - after.astype(np.int16)) > 15, axis=2) & ~mask
    issues = []
    if (~mask).sum() and outside.sum() / (~mask).sum() > 0.001:
        issues.append("图表数据区在汉化后发生变化。")
    localized_lines = _ocr_lines(translated.tobytes("png"))
    for source_text, _ in overlays:
        source_norm = _normalized(source_text)
        if len(source_norm) < 12:
            continue
        strongest = max((SequenceMatcher(None, source_norm, _normalized(line.text)).ratio()
                         for line in localized_lines), default=0.0)
        if strongest >= 0.70:
            issues.append(f"图内仍识别到原英文：{source_text[:35]}")
    return issues


def localize_figure_images(source_pdf: Path, translated_pdf: Path, output_pdf: Path, *, key: str | None = None) -> FigureResult:
    """Overlay translated figure labels; report every uncertain case.

    The output is a draft if ``needs_review`` is true. Callers must not release
    it as a completed translation until the listed pages are checked.
    """
    api_key = (key or os.environ.get("DEEPSEEK_API_KEY", "")).strip()
    if not api_key:
        raise RuntimeError("DeepSeek 接口未配置。")
    source = pymupdf.open(source_pdf)
    target = pymupdf.open(translated_pdf)
    issues: list[FigureIssue] = []
    count = 0
    try:
        if len(source) != len(target):
            issues.append(FigureIssue(0, 0, "译文页数与原稿不同，无法自动定位图表。"))
        else:
            for page_index, (source_page, target_page) in enumerate(zip(source, target), 1):
                source_images = source_page.get_images(full=True)
                target_images = target_page.get_images(full=True)
                if len(source_images) != len(target_images):
                    issues.append(FigureIssue(page_index, 0, "原稿和译文的图片数量不一致。"))
                    continue
                for image_index, (source_ref, target_ref) in enumerate(zip(source_images, target_images), 1):
                    source_rects = source_page.get_image_rects(source_ref[0])
                    target_rects = target_page.get_image_rects(target_ref[0])
                    if len(source_rects) != 1 or len(target_rects) != 1:
                        issues.append(FigureIssue(page_index, image_index, "图片位置不唯一，需要人工核对。"))
                        continue
                    try:
                        png, width, height, image = _png_bytes(source.extract_image(source_ref[0])["image"])
                        lines = _ocr_lines(png)
                        meaningful = {i for i, line in enumerate(lines)
                                      if line.confidence >= 60 and len(_normalized(line.text)) >= 7
                                      and not _is_acronym_or_number(line.text)}
                        proposals = _vision_labels(png, api_key)
                        used: set[int] = set()
                        prepared: list[tuple[pymupdf.Rect, str, float, bool, str, tuple[int, int, int, int]]] = []
                        for proposal in proposals:
                            if not isinstance(proposal, dict):
                                continue
                            source_text = str(proposal.get("source", ""))
                            translated_text = str(proposal.get("zh", "")).strip()
                            if _is_acronym_or_number(source_text):
                                continue
                            matched = _match_line(proposal, lines, width, height, used)
                            if matched is None or not translated_text:
                                issues.append(FigureIssue(page_index, image_index, f"无法精确定位图中文字：{source_text[:35]}"))
                                continue
                            line = lines[matched]
                            used.add(matched)
                            vertical = (line.box[3] - line.box[1]) > 2 * (line.box[2] - line.box[0])
                            rect, expanded_box = _target_rect(target_rects[0], line.box, width, height, vertical, lines)
                            size = _font_size(translated_text, rect, vertical)
                            if size is None or not _white_background(image, line.box, expanded_box, vertical):
                                issues.append(FigureIssue(page_index, image_index, f"图中文字需要人工排版：{source_text[:35]}"))
                                continue
                            prepared.append((rect, translated_text, size, vertical, source_text, expanded_box))
                        missing = meaningful - used
                        for index in sorted(missing):
                            issues.append(FigureIssue(page_index, image_index, f"图中文字漏译或未定位：{lines[index].text[:35]}"))
                        verified_overlays: list[tuple[str, tuple[int, int, int, int]]] = []
                        for rect, translated_text, size, vertical, source_text, expanded_box in prepared:
                            target_page.draw_rect(rect, color=None, fill=(1, 1, 1), overlay=True)
                            fit = target_page.insert_textbox(rect, translated_text, fontname="china-s", fontsize=size,
                                                             rotate=90 if vertical else 0, color=(0.08, 0.08, 0.08), overlay=True)
                            if fit < 0:
                                issues.append(FigureIssue(page_index, image_index, "中文标签排版溢出。"))
                            else:
                                count += 1
                                verified_overlays.append((source_text, expanded_box))
                        for reason in _verify_figure(source_page, target_page, source_rects[0], target_rects[0], width, verified_overlays):
                            issues.append(FigureIssue(page_index, image_index, reason))
                    except RuntimeError as exc:
                        issues.append(FigureIssue(page_index, image_index, str(exc)))
        target.save(output_pdf, garbage=4, deflate=True)
    finally:
        source.close()
        target.close()
    return FigureResult(output_pdf, count, tuple(issues))
