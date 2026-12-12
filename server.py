"""PDF translation API with independent, per-customer pickup codes."""

from __future__ import annotations

import importlib.util
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from input_normalizer import InputError, prepare_upload
from translation_qa import ReviewNeeded, check_translation
from translation_cards import CardError, CardStore, CardUnavailable, configured

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
MAX_FILE_BYTES = int(os.environ.get("TRANSLATION_MAX_FILE_MB", "5")) * 1024 * 1024
MAX_RESPONSE_BYTES = int(os.environ.get("TRANSLATION_MAX_RESPONSE_MB", "5")) * 1024 * 1024
MAX_PAGES = int(os.environ.get("TRANSLATION_MAX_PAGES", "20"))
ALLOWED_ORIGIN = os.environ.get("TRANSLATION_ALLOWED_ORIGIN", "https://2656077503-ui.github.io")
SERVICES = {
    "zh-en": ("zh", "en", "中文译英文"),
    "en-zh-figures": ("en", "zh", "英文译中文"),
}
JOBS: dict[str, dict] = {}
JOBS_BY_INPUT: dict[tuple[str, str, str], str] = {}
JOBS_LOCK = threading.Lock()
JOB_TTL_SECONDS = 3600


def process_pdf(source: bytes, filename: str, code: str, service: str,
                input_sha256: str) -> tuple[bytes, int | None]:
    store = CardStore()
    with tempfile.TemporaryDirectory(prefix="literature-translation-") as directory:
        work = Path(directory)
        prepared = prepare_upload(source, filename, work / "input", max_pages=MAX_PAGES)
        if prepared.needs_ocr:
            raise InputError("检测到图片或扫描页。此类文件需要 OCR、位置校正和逐页核对；当前不能自动交付，请联系商家人工处理。")
        output = work / "output"
        completed = subprocess.run(
            [sys.executable, str(ROOT / "babeldoc_worker.py"), "--input", str(prepared.pdf_path),
             "--output", str(output), "--work", str(work / "engine"), "--service", service],
            capture_output=True, text=True, timeout=900, check=False, cwd=ROOT)
        if completed.returncode:
            messages = completed.stderr + completed.stdout
            if "图表逐页检查未通过" in messages:
                raise InputError("图表文字未通过逐页检查，本次未交付文件。请联系商家核对。")
            if "图片含有文字" in messages:
                raise InputError("图片中含有文字，当前服务无法完成位置校正和逐页核对，请联系商家处理。")
            raise RuntimeError("排版翻译未完成，本次未生成可下载文件。")
        candidates = ([output / "localized.pdf"] if service == "en-zh-figures" else
                      list(output.glob("*.mono.pdf")))
        if len(candidates) != 1 or not candidates[0].is_file():
            raise RuntimeError("未找到唯一的译文 PDF。")
        check_translation(prepared.pdf_path, candidates[0], service)
        result = candidates[0].read_bytes()
        if not result.startswith(b"%PDF-") or len(result) < 100:
            raise RuntimeError("译文文件无效。")
        if len(result) > MAX_RESPONSE_BYTES:
            raise InputError("译文超过下载大小上限，请联系商家处理。")
        committed = store.commit(code, service, input_sha256, result)
        return result, committed["remaining"]


def run_job(job_id: str, source: bytes, filename: str, code: str,
            service: str, input_sha256: str) -> None:
    try:
        result, remaining = process_pdf(source, filename, code, service, input_sha256)
        status, error = "done", ""
    except (InputError, ReviewNeeded) as exc:
        result, remaining, status, error = None, None, "error", str(exc)
    except subprocess.TimeoutExpired:
        result, remaining, status, error = None, None, "error", "处理超时，本次未生成文件。"
    except (CardError, CardUnavailable) as exc:
        result, remaining, status, error = None, None, "error", str(exc)
    except Exception:
        result, remaining, status, error = None, None, "error", "处理失败，本次未生成文件。"
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is not None:
            job.update(status=status, result=result, remaining=remaining,
                       error=error, updated=time.monotonic())


def prune_jobs() -> None:
    now = time.monotonic()
    for job_id, job in list(JOBS.items()):
        if job["status"] != "processing" and now - job["updated"] > JOB_TTL_SECONDS:
            JOBS.pop(job_id, None)
            JOBS_BY_INPUT.pop(job["input_key"], None)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(DIST), **kwargs)

    def log_message(self, format_string: str, *args: object) -> None:
        pass

    def end_headers(self) -> None:
        if self.headers.get("Origin") == ALLOWED_ORIGIN:
            self.send_header("Access-Control-Allow-Origin", ALLOWED_ORIGIN)
            self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type,X-Upload-Filename,X-Pickup-Code")
            self.send_header("Access-Control-Expose-Headers", "X-Translation-Remaining")
            self.send_header("Vary", "Origin")
        super().end_headers()

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.end_headers()

    def send_json(self, status: int, data: dict[str, object]) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_pdf(self, data: bytes, service: str, remaining: int | None) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", f"attachment; filename=translated-{service}.pdf")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Translation-Remaining",
                         "unlimited" if remaining is None else str(remaining))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/api/health":
            ready = (bool(os.environ.get("DEEPSEEK_API_KEY", "").strip())
                     and importlib.util.find_spec("babeldoc") is not None and configured())
            if ready:
                try:
                    ready = CardStore().healthy()
                except CardUnavailable:
                    ready = False
            self.send_json(200, {"ready": ready, "max_pages": MAX_PAGES,
                                 "max_file_bytes": MAX_FILE_BYTES,
                                 "card_required": True,
                                 "card_tiers": [1, 5, 10, "unlimited"],
                                 "formats": ["pdf"]})
            return
        if path.startswith("/api/jobs/"):
            job_id = path.removeprefix("/api/jobs/")
            code = self.headers.get("X-Pickup-Code", "").strip()
            with JOBS_LOCK:
                prune_jobs()
                job = JOBS.get(job_id)
                if job is None or not code or job["code_hash"] != hashlib.sha256(code.encode()).hexdigest():
                    self.send_json(404, {"error": "任务已失效，请重新提交文件；已完成的同一份结果不会重复扣次数。"})
                    return
                status, error = job["status"], job["error"]
                result, service, remaining = job["result"], job["service"], job["remaining"]
            if status == "processing":
                self.send_json(202, {"status": "processing"})
            elif status == "error":
                self.send_json(422, {"status": "error", "error": error})
            else:
                self.send_pdf(result, service, remaining)
            return
        return super().do_GET()

    def do_POST(self) -> None:
        path = urlsplit(self.path)
        if path.path != "/api/generate":
            self.send_json(404, {"error": "页面不存在。"})
            return
        service = parse_qs(path.query).get("service", [""])[0]
        if service not in SERVICES:
            self.send_json(400, {"error": "请选择翻译服务。"})
            return
        code = self.headers.get("X-Pickup-Code", "").strip()
        try:
            store = CardStore()
            card = store.card(code)
        except CardError as exc:
            self.send_json(403, {"error": str(exc)})
            return
        except CardUnavailable as exc:
            self.send_json(503, {"error": str(exc)})
            return
        filename = Path(unquote(self.headers.get("X-Upload-Filename", ""))).name
        if Path(filename).suffix.lower() != ".pdf":
            self.send_json(422, {"error": "目前仅支持可提取文字的 PDF；Word 和图片暂不支持。"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 1 <= length <= MAX_FILE_BYTES:
            self.send_json(413, {"error": f"文件不能为空，且不能超过 {MAX_FILE_BYTES // 1024 // 1024} MB。"})
            return
        try:
            source = self.rfile.read(length)
            if len(source) != length:
                self.send_json(400, {"error": "文件上传不完整，请重试。"})
                return
            input_sha256 = hashlib.sha256(source).hexdigest()
            previous = store.previous(code, service, input_sha256)
            if previous is not None:
                self.send_pdf(previous, service, card["remaining_uses"])
                return
            if card["remaining_uses"] is not None and int(card["remaining_uses"]) < 1:
                raise CardError("领取卡次数已用完，请联系商家为原码补充次数。")
        except CardError as exc:
            self.send_json(403, {"error": str(exc)})
            return
        except CardUnavailable as exc:
            self.send_json(503, {"error": str(exc)})
            return
        input_key = (hashlib.sha256(code.encode()).hexdigest(), service, input_sha256)
        with JOBS_LOCK:
            prune_jobs()
            job_id = JOBS_BY_INPUT.get(input_key)
            if job_id is not None and JOBS[job_id]["status"] == "error":
                JOBS.pop(job_id, None)
                JOBS_BY_INPUT.pop(input_key, None)
                job_id = None
            if job_id is None:
                if sum(job["status"] == "processing" for job in JOBS.values()) >= 1:
                    self.send_json(429, {"error": "当前有文件正在处理，请稍后重试。"})
                    return
                job_id = uuid.uuid4().hex
                JOBS[job_id] = {"input_key": input_key, "code_hash": input_key[0],
                                "service": service, "status": "processing",
                                "error": "", "result": None, "remaining": None,
                                "updated": time.monotonic()}
                JOBS_BY_INPUT[input_key] = job_id
                threading.Thread(target=run_job,
                                 args=(job_id, source, filename, code, service, input_sha256),
                                 daemon=True).start()
        self.send_json(202, {"status": "processing", "job_id": job_id})


if __name__ == "__main__":
    address = (os.environ.get("TRANSLATION_BIND_HOST", "127.0.0.1"),
               int(os.environ.get("TRANSLATION_TEST_PORT", "8799")))
    print(f"Local test server: http://{address[0]}:{address[1]}/", flush=True)
    ThreadingHTTPServer(address, Handler).serve_forever()
