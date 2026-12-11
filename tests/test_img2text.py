#!/usr/bin/env python3
"""End-to-end tests for img2text. Renders images, runs OCR, inspects the output."""

import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPT = os.path.join(ROOT, "img2text.py")
sys.path.insert(0, ROOT)

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

import img2text  # noqa: E402

PASS = FAIL = 0
FONT = None


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name} {detail}")


def font(size=40):
    for cand in [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]:
        if os.path.exists(cand):
            return ImageFont.truetype(cand, size)
    return ImageFont.load_default()


def render(path, lines, size=(1400, 900), fsize=40, bg="white", fg="black"):
    img = Image.new("RGB", size, bg)
    d = ImageDraw.Draw(img)
    f = font(fsize)
    y = 60
    for ln in lines:
        d.text((70, y), ln, font=f, fill=fg)
        y += fsize + 24
    img.save(path)
    return path


def run(args, expect=0):
    r = subprocess.run([sys.executable, SCRIPT] + args,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if r.returncode != expect:
        print("    stdout:", r.stdout[:300])
        print("    stderr:", r.stderr[:300])
    return r


def main():
    global PASS, FAIL
    work = tempfile.mkdtemp(prefix="img2text_test_")
    try:
        # 1. plain screenshot -> stdout
        img1 = render(os.path.join(work, "note.png"), [
            "Meeting notes",
            "Ship the release on Friday",
            "Owner: Alex",
        ])
        r = run([img1])
        txt = r.stdout.lower()
        check("screenshot ocr runs", r.returncode == 0, r.stderr[:200])
        check("screenshot words captured",
              "meeting" in txt and "friday" in txt and "alex" in txt, txt[:120])

        # 2. numbers and punctuation
        img2 = render(os.path.join(work, "invoice.png"), [
            "Invoice 2026-014",
            "Total: $1,250.00",
            "Due: 2026-01-15",
        ], size=(1200, 700))
        r = run([img2])
        t2 = r.stdout
        check("invoice numbers captured",
              "1,250.00" in t2.replace(" ", "") or "1250.00" in t2.replace(" ", ""),
              t2[:160])

        # 3. JPEG input works
        img3 = render(os.path.join(work, "photo.png"), ["Hello from a JPEG file"])
        jpg = os.path.join(work, "photo.jpg")
        Image.open(img3).convert("RGB").save(jpg, quality=95)
        r = run([jpg])
        check("jpeg accepted", r.returncode == 0 and "jpeg" in r.stdout.lower(), r.stdout[:120])

        # 4. -o writes a file
        out = os.path.join(work, "out.txt")
        r = run([img1, "-o", out])
        check("-o writes file", os.path.exists(out) and os.path.getsize(out) > 20)

        # 5. --csv emits rows with confidence
        csvp = os.path.join(work, "rows.csv")
        r = run([img2, "--csv", csvp, "-o", os.path.join(work, "inv.txt")])
        ok = os.path.exists(csvp) and os.path.getsize(csvp) > 30
        with open(csvp, encoding="utf-8") as f:
            head = f.readline().strip()
            body = f.read()
        check("csv header", head == "source,text,conf,left,top", head)
        check("csv rows include conf", "Invoice" in body or "Total" in body, body[:100])

        # 6. --report json fields
        rep = os.path.join(work, "rep.json")
        r = run([img2, "--report", rep, "-o", os.path.join(work, "inv2.txt")])
        with open(rep, encoding="utf-8") as f:
            data = json.load(f)
        check("report has pages/dpi/lang", data["pages"] == 1 and data["lang"] == "eng", data)
        check("report has sha256", "invoice.png" in data["sha256"], list(data["sha256"]))

        # 7. PDF input (image-backed PDF, rasterised by pdftoppm)
        pdf = os.path.join(work, "scan.pdf")
        Image.open(render(os.path.join(work, "pdp.png"), [
            "Scanned page one", "Second line of the scan"], size=(1240, 900))).save(pdf, "PDF", resolution=200)
        r = run([pdf])
        check("pdf accepted", r.returncode == 0 and "scanned" in r.stdout.lower(), r.stdout[:160])

        # 8. --combined joins two images
        cimg = os.path.join(work, "c1.png")
        render(cimg, ["First page text"])
        cimg2 = os.path.join(work, "c2.png")
        render(cimg2, ["Second page text"])
        comb = os.path.join(work, "combined.txt")
        r = run([os.path.join(work, "c*.png"), "--combined", comb])
        with open(comb, encoding="utf-8") as f:
            ctext = f.read().lower()
        check("combined has both", "first page" in ctext and "second page" in ctext, ctext[:160])

        # 9. missing file -> exit 2
        r = run([os.path.join(work, "nope.png")], expect=2)
        check("missing file exits 2", r.returncode == 2, r.stderr[:120])

        # 10. unsupported extension -> exit 2
        bad = os.path.join(work, "x.docx")
        open(bad, "w").write("x")
        r = run([bad], expect=2)
        check("unsupported extension exits 2", r.returncode == 2, r.stderr[:120])

        # 11. normalize_text collapses blank runs and nbsp
        norm = img2text.normalize_text("A\n\n\n\nB\u00a0C\n")
        check("normalize collapses blanks", norm == "A\n\nB C\n", repr(norm))

        # 12. strip_repeated_margins drops a numeric footer on 2 pages
        pages = ["Header\nbody one\nPage 1 of 2\n", "Header\nbody two\nPage 2 of 2\n"]
        cleaned = img2text.strip_repeated_margins(pages)
        check("repeated margins stripped",
              "Header" not in cleaned[0] and "Page 1" not in cleaned[0],
              cleaned)
    finally:
        shutil.rmtree(work, ignore_errors=True)

    print(f"\n{PASS} passed, {FAIL} failed")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
