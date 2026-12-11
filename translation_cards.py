"""Independent bearer codes for the public translation site."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request


CODE_PATTERN = re.compile(r"LIT-P-[0-9a-f]{32}\Z")
SERVICES = frozenset(("zh-en", "en-zh-figures"))


class CardError(ValueError):
    pass


class CardUnavailable(Exception):
    pass


def configured() -> bool:
    return bool(os.environ.get("CLOUDBASE_PG_REST_URL", "").strip()
                and os.environ.get("CLOUDBASE_APIKEY", "").strip())


def new_code() -> str:
    return "LIT-P-" + secrets.token_hex(16)


def code_hash(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


class CardStore:
    def __init__(self) -> None:
        self.base = os.environ.get("CLOUDBASE_PG_REST_URL", "").rstrip("/")
        self.key = os.environ.get("CLOUDBASE_APIKEY", "")
        if not self.base.startswith("https://") or not self.key:
            raise CardUnavailable("领取卡服务暂不可用，请稍后再试。")

    def request(self, method: str, path: str, payload=None, query=None):
        url = self.base + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=body, method=method, headers={
            "Authorization": "Bearer " + self.key,
            "apikey": self.key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Prefer": "return=representation",
        })
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
                return json.loads(raw) if raw else None
        except (urllib.error.URLError, ValueError) as exc:
            raise CardUnavailable("领取卡记录暂不可用，请稍后再试。") from exc

    def healthy(self) -> bool:
        self.request("GET", "/lit_public_translation_cards", query={
            "select": "code_hash", "limit": "0",
        })
        return True

    def card(self, code: str) -> dict:
        if not CODE_PATTERN.fullmatch(code):
            raise CardError("领取卡服务码格式不正确。")
        rows = self.request("GET", "/lit_public_translation_cards", query={
            "code_hash": "eq." + code_hash(code),
            "select": "total_uses,remaining_uses,enabled", "limit": "1",
        })
        if not rows or not rows[0].get("enabled"):
            raise CardError("领取卡无效或已停用。")
        return rows[0]

    def previous(self, code: str, service: str, input_sha256: str):
        rows = self.request("GET", "/lit_public_translation_deliveries", query={
            "code_hash": "eq." + code_hash(code),
            "service": "eq." + service,
            "input_sha256": "eq." + input_sha256,
            "select": "payload_base64", "limit": "1",
        })
        if not rows:
            return None
        try:
            data = base64.b64decode(rows[0]["payload_base64"], validate=True)
        except (KeyError, ValueError, binascii.Error) as exc:
            raise CardUnavailable("已保存的译文暂时无法读取，请稍后重试。") from exc
        if not data.startswith(b"%PDF-"):
            raise CardUnavailable("已保存的译文暂时无法读取，请稍后重试。")
        return data

    def commit(self, code: str, service: str, input_sha256: str, pdf: bytes) -> dict:
        if not CODE_PATTERN.fullmatch(code) or service not in SERVICES:
            raise CardError("领取卡或翻译方式无效。")
        result = self.request("POST", "/rpc/lit_save_public_translation_delivery", {
            "p_code_hash": code_hash(code),
            "p_service": service,
            "p_input_sha256": input_sha256,
            "p_payload_base64": base64.b64encode(pdf).decode("ascii"),
        })
        if not isinstance(result, dict) or not result.get("ok"):
            raise CardError("领取卡次数已用完，或卡片已停用。")
        return result

    def top_up(self, code: str, tier: str) -> dict:
        """Add uses to an existing customer's code; unlimited is permanent."""
        if not CODE_PATTERN.fullmatch(code) or tier not in {"1", "5", "10", "unlimited"}:
            raise CardError("领取码或规格无效。")
        result = self.request("POST", "/rpc/lit_top_up_public_translation_card", {
            "p_code_hash": code_hash(code),
            "p_add_uses": None if tier == "unlimited" else int(tier),
        })
        if not isinstance(result, dict) or not result.get("ok"):
            raise CardError("原领取码不存在或已停用。")
        return result
