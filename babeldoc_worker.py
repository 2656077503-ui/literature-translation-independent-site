"""Run BabelDOC with DeepSeek without placing the API key in shell arguments.

This is the layout-preserving engine for the translation-site prototype.
Inputs and outputs are caller-owned temporary paths; this worker does not retain
documents or translation caches after the caller removes its work directory.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

import pymupdf


def _pages_without_text(pdf_path: Path) -> list[int]:
    """Image-only pages need OCR and layout review before translation."""
    document = pymupdf.open(pdf_path)
    try:
        return [number for number, page in enumerate(document, 1)
                if len(page.get_text().strip()) < 20]
    finally:
        document.close()


def _pages_with_unhandled_image_text(pdf_path: Path, source_lang: str) -> list[int]:
    """Block image labels when this service has no checked overlay path."""
    document = pymupdf.open(pdf_path)
    affected: list[int] = []
    try:
        for number, page in enumerate(document, 1):
            for image in page.get_images(full=True):
                data = document.extract_image(image[0])["image"]
                try:
                    result = subprocess.run(
                        ["tesseract", "stdin", "stdout", "--psm", "11", "-l",
                         "chi_sim" if source_lang == "zh" else "eng"],
                        input=data, capture_output=True, timeout=90, check=False,
                    )
                except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
                    raise RuntimeError("图中文字检查组件不可用，不能自动交付。") from exc
                if result.returncode:
                    raise RuntimeError(f"第 {number} 页图片 OCR 失败，不能自动交付。")
                text = result.stdout.decode("utf-8", errors="replace")
                has_text = (len(re.findall(r"[\u4e00-\u9fff]", text)) >= 4
                            if source_lang == "zh" else
                            len(re.findall(r"[A-Za-z]", text)) >= 12)
                if has_text:
                    affected.append(number)
                    break
    finally:
        document.close()
    return affected


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--service", required=True, choices=("zh-en", "en-zh-figures"))
    args = parser.parse_args()

    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key:
        parser.error("DEEPSEEK_API_KEY is not set")
    if not args.input.is_file():
        parser.error("input PDF does not exist")
    scan_pages = _pages_without_text(args.input)
    if scan_pages:
        parser.error(f"第 {', '.join(map(str, scan_pages))} 页没有可提取正文；扫描件须先 OCR、位置校正并逐页检查，暂不能自动交付。")
    if args.service != "en-zh-figures":
        image_text_pages = _pages_with_unhandled_image_text(args.input, "zh" if args.service == "zh-en" else "en")
        if image_text_pages:
            parser.error(f"第 {', '.join(map(str, image_text_pages))} 页图片含有文字；本服务尚未完成图中文字位置校正和逐页复核，暂不能自动交付。")
    args.output.mkdir(parents=True, exist_ok=True)
    args.work.mkdir(parents=True, exist_ok=True)

    # BabelDOC speaks an OpenAI-compatible protocol. DeepSeek's Flash model
    # otherwise reasons by default; translation must return only final text.
    import babeldoc.main as babeldoc_main

    original_translator = babeldoc_main.OpenAITranslator

    class DeepSeekTranslator(original_translator):
        def __init__(self, *translator_args, **translator_kwargs):
            super().__init__(*translator_args, **translator_kwargs)
            self.extra_body["thinking"] = {"type": "disabled"}
            self.add_cache_impact_parameters("thinking", "disabled")

    babeldoc_main.OpenAITranslator = DeepSeekTranslator
    source_lang, target_lang = ("zh", "en") if args.service == "zh-en" else ("en", "zh")
    argv = [
        "babeldoc",
        "--files", str(args.input),
        "--output", str(args.output),
        "--working-dir", str(args.work),
        "--lang-in", source_lang,
        "--lang-out", target_lang,
        "--openai",
        "--openai-model", os.environ.get("DEEPSEEK_TRANSLATION_MODEL", "deepseek-flash"),
        "--openai-base-url", "https://api.deepseek.com",
        "--openai-api-key", key,
        "--qps", "2",
        "--watermark-output-mode", "no_watermark",
    ]
    argv.append("--no-dual")
    sys.argv = argv
    babeldoc_main.cli()
    if args.service == "en-zh-figures":
        from figure_localizer import localize_figure_images

        candidates = list(args.output.glob("*.mono.pdf"))
        if len(candidates) != 1:
            raise RuntimeError("无法唯一定位译文 PDF，需逐页核对。")
        raw_pdf = args.work / "raw-unlocalized.pdf"
        candidates[0].replace(raw_pdf)
        reviewed_pdf = args.output / "localized.pdf"
        try:
            result = localize_figure_images(args.input, raw_pdf, reviewed_pdf, key=key)
        except Exception:
            reviewed_pdf.unlink(missing_ok=True)
            raise
        if result.needs_review:
            # Keep a draft only in the caller-owned work directory. Never
            # expose it as a completed customer download.
            reviewed_pdf.replace(args.work / "localized-needs-review.pdf")
            reasons = "; ".join(f"第{i.page}页图{i.image}: {i.reason}" for i in result.issues)
            raise RuntimeError(f"图表逐页检查未通过：{reasons}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
