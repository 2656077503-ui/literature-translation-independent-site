"""Reject grossly mismatched translations before exposing a customer download."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

import pymupdf


class ReviewNeeded(Exception):
    pass


def check_translation(source_pdf: Path, translated_pdf: Path, service: str) -> None:
    source = pymupdf.open(source_pdf)
    target = pymupdf.open(translated_pdf)
    try:
        if len(source) != len(target):
            raise ReviewNeeded("译文页数与原稿不同，需人工检查是否漏页。")
        pairs = [(a.get_text("text", sort=True).strip(), b.get_text("text", sort=True).strip())
                 for a, b in zip(source, target)]
    finally:
        source.close()
        target.close()
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key:
        raise ReviewNeeded("译文核对服务不可用。")
    for number, (original, translation) in enumerate(pairs, 1):
        if len(original) < 20 or len(translation) < 20:
            raise ReviewNeeded(f"第 {number} 页缺少可核对的正文。")
        prompt = (
            "你是学术论文翻译交付前的独立核对员。比较原文与译文，判断是否为同一页内容。"
            "严格检查标题、关键事实、数量、日期、统计结果、否定与比较方向、引用编号；"
            "如果译文是无关的占位句、出现重大遗漏或重大事实错误，ok=false。"
            "双语对照页包含原文时，只评价其中的目标语言译文。"
            "普通的术语差异或可接受意译不判失败。只返回 JSON："
            '{"ok":true或false,"issue":"一句话说明最严重的问题"}。'
        )
        payload = {
            "model": os.environ.get("DEEPSEEK_TRANSLATION_MODEL", "deepseek-flash"),
            "thinking": {"type": "disabled"},
            "response_format": {"type": "json_object"},
            "max_tokens": 400,
            "messages": [{"role": "user", "content": prompt + "\n服务：" + service +
                          "\n原文：\n" + original[:15000] + "\n译文：\n" + translation[:15000]}],
        }
        request = urllib.request.Request(
            "https://api.deepseek.com/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                answer = json.load(response)
            if answer.get("choices", [{}])[0].get("finish_reason") != "stop":
                raise ReviewNeeded(f"第 {number} 页核对未完成。")
            verdict = json.loads(answer["choices"][0]["message"]["content"])
        except (urllib.error.URLError, TimeoutError, KeyError, IndexError, TypeError, ValueError) as exc:
            raise ReviewNeeded(f"第 {number} 页核对暂不可用。") from exc
        if verdict.get("ok") is not True:
            reason = str(verdict.get("issue", "译文与原稿存在明显差异。"))[:120]
            raise ReviewNeeded(f"第 {number} 页需要人工核对：{reason}")
