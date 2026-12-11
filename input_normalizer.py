"""Normalize PDF, Word, and image uploads into a PDF for later translation.

The caller owns ``work_dir`` and must remove it after processing. Image-only
inputs still require OCR and visual review before any translated result is
released; this module does not claim that normalization is translation.
"""

from __future__ import annotations

import io
import shutil
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path

import pymupdf
from PIL import Image, ImageOps


MAX_UPLOAD_BYTES = 30 * 1024 * 1024
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}
WORD_SUFFIXES = {".doc", ".docx"}


class InputError(Exception):
    pass


@dataclass(frozen=True)
class PreparedInput:
    pdf_path: Path
    kind: str
    page_count: int
    text_pages: int
    image_pages: int

    @property
    def needs_ocr(self) -> bool:
        return self.text_pages < self.page_count


def _check_word_signature(data: bytes, suffix: str) -> None:
    if suffix == ".doc":
        if not data.startswith(bytes.fromhex("D0CF11E0A1B11AE1")):
            raise InputError("这不是有效的 .doc 文件。")
        return
    if not zipfile.is_zipfile(io.BytesIO(data)):
        raise InputError("这不是有效的 .docx 文件。")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = set(archive.namelist())
    if "[Content_Types].xml" not in names or "word/document.xml" not in names:
        raise InputError("这不是有效的 Word 文档。")


def _convert_word(source: Path, destination: Path, work_dir: Path) -> None:
    executable = shutil.which("libreoffice") or shutil.which("soffice")
    if not executable:
        raise InputError("服务器尚未安装 Word 转换组件，暂不能处理 Word 文件。")
    profile = (work_dir / "libreoffice-profile").as_uri()
    try:
        result = subprocess.run(
            [executable, f"-env:UserInstallation={profile}", "--headless", "--convert-to", "pdf", "--outdir", str(work_dir), str(source)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise InputError("Word 转 PDF 超时，请检查文件是否损坏。") from exc
    converted = work_dir / f"{source.stem}.pdf"
    if result.returncode or not converted.is_file() or converted.stat().st_size < 100:
        raise InputError("Word 无法转换成 PDF，请用 Word/WPS 另存为 .docx 或 PDF 后重试。")
    converted.replace(destination)


def _convert_image(data: bytes, destination: Path) -> None:
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            if image.width < 32 or image.height < 32:
                raise InputError("图片太小，无法可靠识别文字。")
            image = ImageOps.exif_transpose(image).convert("RGB")
            image_bytes = io.BytesIO()
            image.save(image_bytes, format="PNG")
            width, height = image.size
    except (OSError, ValueError) as exc:
        raise InputError("图片无法读取，请上传清晰的 JPG、PNG、WebP 或 TIFF。") from exc
    max_side = 842.0
    scale = min(1.0, max_side / max(width, height))
    page_width, page_height = width * scale, height * scale
    document = pymupdf.open()
    try:
        page = document.new_page(width=page_width, height=page_height)
        page.insert_image(page.rect, stream=image_bytes.getvalue())
        document.save(destination, deflate=True)
    finally:
        document.close()


def prepare_upload(data: bytes, filename: str, work_dir: Path, *, max_pages: int = 12) -> PreparedInput:
    """Prepare one upload. ``work_dir`` must be a fresh, caller-owned directory."""
    if not 1 <= len(data) <= MAX_UPLOAD_BYTES:
        raise InputError("文件不能为空，且不能超过 30 MB。")
    suffix = Path(filename).suffix.lower()
    if suffix not in {".pdf", *WORD_SUFFIXES, *IMAGE_SUFFIXES}:
        raise InputError("请上传 PDF、Word（.docx/.doc）或图片。")
    work_dir.mkdir(parents=True, exist_ok=True)
    destination = work_dir / "normalized.pdf"
    if suffix == ".pdf":
        if not data.startswith(b"%PDF-"):
            raise InputError("这不是有效的 PDF 文件。")
        destination.write_bytes(data)
        kind = "pdf"
    elif suffix in WORD_SUFFIXES:
        _check_word_signature(data, suffix)
        source = work_dir / f"source{suffix}"
        source.write_bytes(data)
        _convert_word(source, destination, work_dir)
        kind = "word"
    else:
        _convert_image(data, destination)
        kind = "image"
    try:
        document = pymupdf.open(destination)
        if document.is_encrypted:
            raise InputError("文件已加密，请提供可读取的版本。")
        count = len(document)
        if not 1 <= count <= max_pages:
            raise InputError(f"内测版每次支持 1—{max_pages} 页。")
        text_pages = sum(bool(page.get_text("text").strip()) for page in document)
        image_pages = sum(bool(page.get_images()) for page in document)
        return PreparedInput(destination, kind, count, text_pages, image_pages)
    except (pymupdf.FileDataError, pymupdf.EmptyFileError) as exc:
        raise InputError("文件转换后无法读取，请换一份文件。") from exc
    finally:
        if "document" in locals():
            document.close()
