# img2text

Turn screenshots, scans and image-only PDFs into **clean, editable text** — offline, with no API keys and no model downloads.

Most "free OCR" tools either need a cloud account or dump a wall of text with the line breaks in the wrong places. This one runs Tesseract 5 locally, pre-processes the image, and returns text you can paste straight into Word or Excel.

```sh
pip install pillow
sudo apt install tesseract-ocr poppler-utils   # tesseract + PDF rasteriser

python3 img2text.py screenshot.png                  # text to stdout
python3 img2text.py invoice.png -o invoice.txt      # text file
python3 img2text.py scan.pdf -o scan.txt            # every page of a PDF
python3 img2text.py *.png --combined all.txt        # many images, one file
python3 img2text.py invoice.png --csv lines.csv     # one row per line + confidence
python3 img2text.py page.png --report stats.json    # pages, lines, mean confidence
```

## What it handles

| Input | How it is read |
|---|---|
| Screenshots (PNG/JPG/WebP/BMP/TIFF) | Grayscale + autocontrast, 2× upscale for small images |
| Scans with uneven lighting | Autocontrast with 1% cutoff |
| Image-only PDFs | Rasterised with `pdftoppm` at `--dpi` (default 300), one page at a time |
| Mixed-language pages | `--lang eng+chi_sim` etc. when the tesseract packs are installed |

## Output quality

* **Line structure preserved** — `--psm 6` treats the page as one uniform block, which is the right choice for invoices, receipts, screenshots and forms.
* **Repeated headers/footers removed** — a first/last line that repeats across pages (with digits normalised, so `Page 1 of 2` and `Page 2 of 2` match) is dropped from the body text.
* **Whitespace cleaned** — non-breaking spaces, zero-width characters and runs of blank lines are collapsed.
* **Confidence report** — `--report` writes mean confidence, the number of low-confidence lines (<60) and a SHA-256 of every input, so a reviewer can see exactly what was read.
* **`--csv`** — every OCR line with its confidence and pixel position, for spreadsheet work or for auditing a bad scan.

## Honest limits

* Handwriting is not reliable — print is.
* Rotated or perspective-skewed photos will lose accuracy; deskew before sending.
* Very low-resolution images (under ~100 dpi) degrade badly.
* Text inside photos of screens (moiré) needs a real cleanup pass.

If a page cannot be read, the tool exits non-zero with a message rather than writing an empty file.

## Tests

```sh
python3 tests/test_img2text.py
```

15 checks: screenshot, invoice numbers, JPEG, `-o`, `--csv` header and rows, `--report` fields, PDF input, `--combined`, missing file, unsupported extension, blank-line normalisation, repeated-margin stripping.

## License

MIT.
