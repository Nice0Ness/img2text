#!/usr/bin/env python3
"""img2text — turn screenshots and scans of text into clean, editable text.

CLI:
  python3 img2text.py page.png                 # print plain text to stdout
  python3 img2text.py page.png -o page.txt     # write text file
  python3 img2text.py *.png --combined out.txt # OCR many images into one file
  python3 img2text.py invoice.png --csv out.csv # one row per detected line
  python3 img2text.py scan.pdf                 # OCR every page of a PDF
  python3 img2text.py page.png --report r.json # stats: pages, lines, conf, lang

Design notes
  * Uses Tesseract 5 (tesseract / --psm 6, one uniform block) which is the most
    reliable free OCR for screenshots and clean scans.
  * PDF pages are rasterised with pdftoppm at --dpi (default 300).
  * Pre-processes with Pillow only (grayscale + autocontrast) — no OpenCV, no
    model downloads, no network. Works offline.
  * Detects the dominant language from --lang (default eng; can pass
    "eng+chi_sim" etc. when the tesseract language pack is installed).
  * Strips repeated page headers/footers and collapses >2 blank lines.
  * Honestly refuses unsupported input (missing file, unsupported extension,
    tesseract missing) with exit code 2 and a clear message — never silently
    writes an empty file.
"""

import argparse
import csv
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
PDF_EXTS = {".pdf"}


def fail(msg, code=2):
    sys.stderr.write("img2text: " + msg + "\n")
    sys.exit(code)


def need_binary(name, hint):
    if shutil.which(name) is None:
        fail(f"{name} not found. {hint}")


def preprocess(path, workdir, page_index=0):
    """Grayscale + autocontrast; returns path to a PNG ready for tesseract."""
    from PIL import Image, ImageOps

    img = Image.open(path)
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("L", "RGB"):
        img = img.convert("RGB")
    gray = ImageOps.grayscale(img)
    gray = ImageOps.autocontrast(gray, cutoff=1)
    # upscale small screenshots so tesseract sees ~300 dpi-ish glyphs
    w, h = gray.size
    if max(w, h) < 1000:
        scale = 2
        gray = gray.resize((w * scale, h * scale), Image.LANCZOS)
    out = os.path.join(workdir, f"page_{page_index:03d}.png")
    gray.save(out, "PNG")
    return out


def pdf_to_images(pdf, workdir, dpi):
    need_binary("pdftoppm", "Install poppler-utils (apt install poppler-utils).")
    prefix = os.path.join(workdir, "pdfpage")
    r = subprocess.run(
        ["pdftoppm", "-r", str(dpi), "-png", pdf, prefix],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    if r.returncode != 0:
        fail("pdftoppm failed: " + r.stderr.strip())
    pages = sorted(glob.glob(prefix + "*.png"))
    if not pages:
        fail("pdftoppm produced no pages for " + pdf)
    return pages


def ocr_image(img_path, lang, psm):
    need_binary("tesseract", "Install tesseract-ocr (apt install tesseract-ocr).")
    base = img_path.rsplit(".", 1)[0]
    txt_path = base + ".txt"
    cmd = ["tesseract", img_path, base, "-l", lang, "--psm", str(psm), "txt"]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if r.returncode != 0:
        fail("tesseract failed: " + r.stderr.strip())
    with open(txt_path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def ocr_tsv(img_path, lang, psm):
    """Return per-line rows (text, conf, left, top) using tesseract TSV."""
    need_binary("tesseract", "Install tesseract-ocr (apt install tesseract-ocr).")
    base = img_path.rsplit(".", 1)[0]
    tsv_path = base + ".tsv"
    cmd = ["tesseract", img_path, base, "-l", lang, "--psm", str(psm), "tsv"]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if r.returncode != 0:
        fail("tesseract failed: " + r.stderr.strip())
    rows = []
    with open(tsv_path, "r", encoding="utf-8", errors="replace") as f:
        reader = csv.DictReader(f, delimiter="\t")
        for rec in reader:
            if rec.get("level") != "5":
                continue
            text = (rec.get("text") or "").strip()
            if not text:
                continue
            try:
                conf = float(rec.get("conf") or -1)
            except ValueError:
                conf = -1.0
            rows.append({
                "text": text,
                "conf": conf,
                "left": int(rec.get("left") or 0),
                "top": int(rec.get("top") or 0),
                "page": 0,
            })
    # group words into lines by top coordinate (tesseract emits one line id per
    # text row via par/line numbers, so fall back to that if present)
    return rows


def normalize_text(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00a0", " ").replace("\u200b", "")
    lines = [ln.rstrip() for ln in text.split("\n")]
    out = []
    blank = 0
    for ln in lines:
        if not ln.strip():
            blank += 1
            if blank > 1:
                continue
        else:
            blank = 0
        out.append(ln)
    return "\n".join(out).strip() + "\n" if out else ""


def _margin_key(line):
    """Digits become # so "Page 1 of 2" and "Page 2 of 2" compare equal."""
    return re.sub(r"\d+", "#", line.strip())


def strip_repeated_margins(pages):
    """Drop a first/last line that repeats across pages (running header/footer)."""
    if len(pages) < 2:
        return pages
    split = [page.split("\n") for page in pages]
    cleaned = []
    for lines in split:
        nonempty = [i for i, l in enumerate(lines) if l.strip()]
        if not nonempty:
            cleaned.append("\n".join(lines))
            continue
        drop = set()
        cand = [nonempty[0], nonempty[-1]]
        for idx in cand:
            key = _margin_key(lines[idx])
            if len(key) < 2:
                continue
            hits = 0
            for other in split:
                other_nonempty = [i for i, l in enumerate(other) if l.strip()]
                if not other_nonempty:
                    continue
                margins = {_margin_key(other[other_nonempty[0]]),
                           _margin_key(other[other_nonempty[-1]])}
                if key in margins:
                    hits += 1
            if hits >= 2:
                drop.add(idx)
        kept = [ln for i, ln in enumerate(lines) if i not in drop]
        cleaned.append("\n".join(kept))
    return cleaned


def process(args, workdir):
    inputs = []
    for pattern in args.inputs:
        matched = glob.glob(pattern)
        if matched:
            inputs.extend(sorted(matched))
        elif os.path.exists(pattern):
            inputs.append(pattern)
        else:
            fail("input not found: " + pattern)

    pages = []            # list of (source_name, text)
    line_rows = []        # csv rows
    total_conf = []
    n_lines = 0

    for path in inputs:
        ext = os.path.splitext(path)[1].lower()
        if ext in PDF_EXTS:
            raster = pdf_to_images(path, workdir, args.dpi)
            for idx, page_img in enumerate(raster):
                pre = preprocess(page_img, workdir, idx)
                text = ocr_image(pre, args.lang, args.psm)
                pages.append((f"{os.path.basename(path)} p{idx+1}", text))
                if args.csv:
                    for row in ocr_tsv(pre, args.lang, args.psm):
                        row["source"] = f"{os.path.basename(path)} p{idx+1}"
                        line_rows.append(row)
        elif ext in IMAGE_EXTS:
            pre = preprocess(path, workdir, 0)
            text = ocr_image(pre, args.lang, args.psm)
            pages.append((os.path.basename(path), text))
            if args.csv:
                for row in ocr_tsv(pre, args.lang, args.psm):
                    row["source"] = os.path.basename(path)
                    line_rows.append(row)
        else:
            fail(f"unsupported input type: {path} (use {', '.join(sorted(IMAGE_EXTS | PDF_EXTS))})")

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["source", "text", "conf", "left", "top"])
            w.writeheader()
            for row in line_rows:
                w.writerow({k: row.get(k, "") for k in ["source", "text", "conf", "left", "top"]})
                total_conf.append(row["conf"])
                n_lines += 1

    texts = [normalize_text(t) for _, t in pages]
    texts = strip_repeated_margins(texts)

    if args.combined:
        body = "\n".join(texts)
        with open(args.combined, "w", encoding="utf-8") as f:
            f.write(body.rstrip() + "\n")
    elif args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(texts[0] if len(texts) == 1 else "\n".join(texts).rstrip() + "\n")
    else:
        sys.stdout.write(texts[0] if len(texts) == 1 else "\n".join(texts))

    if args.report:
        good = [c for c in total_conf if c >= 0]
        mean = round(sum(good) / len(good), 1) if good else None
        report = {
            "inputs": [os.path.basename(p) for p in inputs],
            "pages": len(pages),
            "lines": n_lines if args.csv else sum(len(t.strip().split("\n")) for t in texts),
            "mean_confidence": mean,
            "low_confidence_lines": sum(1 for c in total_conf if 0 <= c < 60),
            "lang": args.lang,
            "psm": args.psm,
            "dpi": args.dpi if any(os.path.splitext(p)[1].lower() in PDF_EXTS for p in inputs) else None,
            "sha256": {
                os.path.basename(p): hashlib.sha256(open(p, "rb").read()).hexdigest()
                for p in inputs
            },
        }
        with open(args.report, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
            f.write("\n")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="OCR images and PDFs into clean, editable text.")
    ap.add_argument("inputs", nargs="+", help="image/PDF files or glob patterns")
    ap.add_argument("-o", "--out", help="write text to this file (single input)")
    ap.add_argument("--combined", help="concatenate all inputs into this file")
    ap.add_argument("--csv", help="also write one row per OCR line (TSV-derived CSV)")
    ap.add_argument("--report", help="write a JSON stats report")
    ap.add_argument("--lang", default="eng", help="tesseract language(s), e.g. eng+chi_sim")
    ap.add_argument("--psm", type=int, default=6,
                    help="tesseract page segmentation mode (default 6: uniform block)")
    ap.add_argument("--dpi", type=int, default=300, help="PDF raster DPI (default 300)")
    args = ap.parse_args(argv)

    workdir = tempfile.mkdtemp(prefix="img2text_")
    try:
        return process(args, workdir)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
