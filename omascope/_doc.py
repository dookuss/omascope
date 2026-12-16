"""Bounded, descriptor-pinned PDF, DOCX, and scanned-PDF OCR extraction."""

import io
import os
import re
import shutil
import stat
import tempfile
import xml.etree.ElementTree as ET
import zipfile

DOC_BYTES = 16 * 1024 * 1024
DOCX_XML_CAP = 4 * 1024 * 1024
MAX_PDF_PAGES = 20
MAX_OCR_PAGES = 5
_PAGE_RANGE = re.compile(r'^(\d{1,4})(?:-(\d{1,4}))?$')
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


def _run_memfd(argv, data, budget, exec_fn, ok=(0,)):
    with os.fdopen(os.memfd_create('omascope-doc', os.MFD_CLOEXEC), 'w+b') as mem:
        mem.write(data)
        mem.seek(0)
        return exec_fn(argv, budget, stdin=mem, ok=ok)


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
    capped_last = min(last, first + MAX_OCR_PAGES - 1)
    pages_text = []
    with tempfile.TemporaryDirectory(prefix='omascope-ocr-') as tmpdir:
        prefix = os.path.join(tmpdir, 'page')
        _run_memfd(
            [os.path.abspath(pdftoppm), '-png', '-r', '150', '-f', str(first), '-l', str(capped_last), '-', prefix],
            data, budget, b._exec,
        )
        pngs = sorted(
            os.path.join(tmpdir, name) for name in os.listdir(tmpdir) if name.endswith('.png')
        )
        for idx, png in enumerate(pngs, first):
            budget.remaining()
            with open(png, 'rb') as img_file:
                img_bytes = img_file.read(8 * 1024 * 1024)
            out = _run_memfd(
                [os.path.abspath(tesseract), 'stdin', 'stdout', '-l', 'eng', '--psm', '6'],
                img_bytes, budget, b._exec,
            )
            pages_text.append(f'--- Page {idx} (OCR) ---\n' + out.decode('utf-8', errors='replace').strip())
    return '\n\n'.join(pages_text), capped_last < last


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

    # Give OCR operations a slightly roomier cooperative budget (still bounded by supervisor wall limit).
    policy.budget.deadline = max(policy.budget.deadline, policy.budget.deadline + 6.0)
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
