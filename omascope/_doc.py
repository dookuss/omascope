"""Bounded, descriptor-pinned PDF, DOCX, and scanned-PDF OCR extraction."""

import io
import os
import re
import resource
import shutil
import time
import xml.etree.ElementTree as ET
import zipfile

DOC_BYTES = 16 * 1024 * 1024
DOCX_XML_CAP = 4 * 1024 * 1024
MAX_PDF_PAGES = 20
MAX_OCR_PAGES = 5
OCR_MAX_DIM = 1600
OCR_PAGE_PNG_BYTES = 4 * 1024 * 1024
OCR_TOTAL_PNG_BYTES = 12 * 1024 * 1024
SUBPROCESS_AS_BYTES = 512 * 1024 * 1024
SUBPROCESS_CPU_SECONDS = 8
_DOC_RLIMITS = {
    resource.RLIMIT_AS: SUBPROCESS_AS_BYTES,
    resource.RLIMIT_FSIZE: 0,
    resource.RLIMIT_CPU: SUBPROCESS_CPU_SECONDS,
    resource.RLIMIT_CORE: 0,
}
_DOC_ENV = {'OMP_THREAD_LIMIT': '1'}
_PAGE_RANGE = re.compile(r'^(\d{1,4})(?:-(\d{1,4}))?$')
_PDF_PAGES_RE = re.compile(r'^Pages:\s*(\d+)\s*$', re.MULTILINE)
_IMAGE_EXTS = frozenset(('png', 'jpg', 'jpeg', 'webp', 'tif', 'tiff', 'bmp'))


def _parse_pages(raw, max_span, fail):
    if raw is None:
        return 1, max_span
    if not isinstance(raw, str):
        fail('invalid_argument', 'pages must be a string like "1-5" or "2".')
    match = _PAGE_RANGE.match(raw.strip())
    if not match:
        fail('invalid_argument', 'pages must be a page number or range like "1-5".')
    first = int(match.group(1))
    last = int(match.group(2)) if match.group(2) else first
    if first < 1 or last < first:
        fail('invalid_argument', 'pages range must be positive and ascending.')
    if last - first + 1 > max_span:
        last = first + max_span - 1
    return first, last


def _extract_docx(data, fail):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            info = archive.getinfo('word/document.xml')
            if info.file_size > DOCX_XML_CAP:
                fail('file_too_large', 'DOCX XML exceeds safe extraction cap.')
            xml_bytes = archive.read(info)
    except (zipfile.BadZipFile, KeyError, RuntimeError):
        fail('unsupported_format', 'Could not parse DOCX document.')
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        fail('unsupported_format', 'Malformed DOCX XML.')

    lines = []
    for elem in root.iter():
        if elem.tag.endswith('}p') or elem.tag == 'p':
            parts = []
            for node in elem.iter():
                tag = node.tag.rsplit('}', 1)[-1]
                if tag == 't' and node.text:
                    parts.append(node.text)
                elif tag == 'tab':
                    parts.append('\t')
                elif tag == 'br':
                    parts.append('\n')
            text = ''.join(parts)
            for sub in text.split('\n'):
                lines.append(sub)
    return '\n'.join(lines)


def _run_memfd(argv, data, budget, exec_fn, ok=(0,), *, max_bytes=None):
    with os.fdopen(os.memfd_create('omascope-doc', os.MFD_CLOEXEC), 'w+b') as mem:
        mem.write(data)
        mem.seek(0)
        return exec_fn(
            argv, budget, stdin=mem, ok=ok,
            max_bytes=max_bytes, rlimits=_DOC_RLIMITS, extra_env=_DOC_ENV,
        )


def _pdf_page_count(data, budget, b):
    pdfinfo = shutil.which('pdfinfo')
    if not pdfinfo:
        return None
    try:
        raw = _run_memfd([os.path.abspath(pdfinfo), '-'], data, budget, b._exec)
    except b._RequestError:
        return None
    match = _PDF_PAGES_RE.search(raw.decode('utf-8', errors='replace'))
    return int(match.group(1)) if match else None


def _extract_pdf_text(data, first, last, budget, b):
    tool = shutil.which('pdftotext')
    if not tool:
        b._fail('tool_unavailable', 'pdftotext is not on PATH.')
    raw = _run_memfd(
        [os.path.abspath(tool), '-layout', '-enc', 'UTF-8', '-f', str(first), '-l', str(last), '-', '-'],
        data, budget, b._exec,
    )
    return raw.decode('utf-8', errors='replace')


def _ocr_pdf(data, first, last, budget, b):
    pdftoppm = shutil.which('pdftoppm')
    tesseract = shutil.which('tesseract')
    if not pdftoppm or not tesseract:
        b._fail('tool_unavailable', 'PDF OCR requires pdftoppm and tesseract on PATH.')
    total_pages = _pdf_page_count(data, budget, b)
    effective_last = min(last, total_pages) if total_pages is not None else last
    if effective_last < first:
        return '', False
    capped_last = min(effective_last, first + MAX_OCR_PAGES - 1)
    truncated = capped_last < effective_last
    pages_text = []
    remaining_png = OCR_TOTAL_PNG_BYTES
    pdftoppm_abs = os.path.abspath(pdftoppm)
    tesseract_abs = os.path.abspath(tesseract)
    for page in range(first, capped_last + 1):
        try:
            budget.remaining()
            if remaining_png <= 0:
                truncated = True
                break
            # Stream one dimension-bounded PNG directly via stdout with RLIMIT_FSIZE=0
            # so no temporary raster files ever touch disk and huge MediaBoxes cannot OOM.
            png_bytes = _run_memfd(
                [
                    pdftoppm_abs, '-png', '-singlefile',
                    '-scale-to', str(OCR_MAX_DIM),
                    '-f', str(page), '-l', str(page), '-',
                ],
                data, budget, b._exec,
                ok=(0, 99) if page > first else (0,),
                max_bytes=min(OCR_PAGE_PNG_BYTES, remaining_png),
            )
            if not png_bytes:
                break
            remaining_png -= len(png_bytes)
            out = _run_memfd(
                [tesseract_abs, 'stdin', 'stdout', '-l', 'eng', '--psm', '6'],
                png_bytes, budget, b._exec,
            )
            pages_text.append(f'--- Page {page} (OCR) ---\n' + out.decode('utf-8', errors='replace').strip())
        except b._Stop:
            if pages_text:
                truncated = True
                break
            raise
    return '\n\n'.join(pages_text), truncated


def _ocr_image(data, budget, b):
    tesseract = shutil.which('tesseract')
    if not tesseract:
        b._fail('tool_unavailable', 'Image OCR requires tesseract on PATH.')
    out = _run_memfd(
        [os.path.abspath(tesseract), 'stdin', 'stdout', '-l', 'eng', '--psm', '6'],
        data, budget, b._exec,
    )
    return out.decode('utf-8', errors='replace')


def read_document(policy, roots, home, args, caps, b):
    if not caps.get('documents', True):
        b._fail('disabled', 'Document extraction is disabled in OmaScope settings.')
    start = b._positive(args, 'start', 1, (1 << 31) - 1)
    count = b._positive(args, 'count', 80, b.ROW_LIMIT)
    offset = b._non_negative(args, 'offset', 0, b.FILE_BYTES)
    ocr_arg = args.get('ocr')
    if ocr_arg is not None and type(ocr_arg) is not bool:
        b._fail('invalid_argument', 'ocr must be a boolean.')

    path = b._absolute(args.get('path'), roots[0] if len(roots) == 1 else None, home)
    if not any(b._inside(path, root) for root in roots):
        b._fail('outside_scope', 'The selected document is outside active roots.')
    ext = os.path.splitext(os.path.basename(path).casefold())[1].lstrip('.')
    if ext not in ('pdf', 'docx') and ext not in _IMAGE_EXTS:
        b._fail('unsupported_format', 'readDocument supports pdf, docx, and image OCR files.')

    # Give OCR operations a bounded cooperative budget (never exceeding +9s from now).
    if ext == 'pdf' or ext in _IMAGE_EXTS:
        now = time.monotonic()
        policy.budget.deadline = min(now + 9.0, max(policy.budget.deadline, now + 6.0))
    try:
        with policy.pin(path) as fd:
            info = os.fstat(fd)
            if not b._regular(info):
                raise PermissionError
            data = b._bytes(fd, info, policy.budget, DOC_BYTES)
    except OSError:
        b._fail('not_available', 'The selected document is not accessible or is excluded.')
    if data is None:
        b._fail('file_too_large', 'The selected document exceeds the 16 MiB safety limit.')

    ocr_used = False
    page_range = None
    if ext == 'docx':
        text = _extract_docx(data, b._fail)
        fmt = 'docx'
    elif ext in _IMAGE_EXTS:
        if not caps.get('ocr', True):
            b._fail('disabled', 'OCR is disabled in OmaScope settings.')
        text = _ocr_image(data, policy.budget, b)
        ocr_used = True
        fmt = 'image'
    else:
        fmt = 'pdf'
        first, last = _parse_pages(args.get('pages'), MAX_PDF_PAGES, b._fail)
        page_range = f'{first}-{last}' if first != last else str(first)
        if ocr_arg is True:
            if not caps.get('ocr', True):
                b._fail('disabled', 'OCR is disabled in OmaScope settings.')
            text, ocr_truncated = _ocr_pdf(data, first, last, policy.budget, b)
            ocr_used = True
            policy.budget.truncated |= ocr_truncated
        else:
            text = _extract_pdf_text(data, first, last, policy.budget, b)
            # Auto-fallback to OCR for scanned/pictured PDFs when text layer is empty.
            if ocr_arg is None and len(''.join(text.split())) < 20 and caps.get('ocr', True):
                if shutil.which('pdftoppm') and shutil.which('tesseract'):
                    text, ocr_truncated = _ocr_pdf(data, first, last, policy.budget, b)
                    ocr_used = True
                    policy.budget.truncated |= ocr_truncated

    encoded = text.encode('utf-8', errors='replace')
    result = {
        'path': path,
        'format': fmt,
        'ocrUsed': ocr_used,
        'lines': [],
        'truncated': False,
    }
    if page_range is not None:
        result['pages'] = page_range
    return b._collect(
        b._read_rows(encoded, start, count, policy.budget, offset=offset),
        result, 'lines', count, policy.budget,
    )
