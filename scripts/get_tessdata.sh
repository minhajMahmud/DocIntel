#!/bin/sh
# Ubuntu's tesseract-ocr-ben (4.00.00alpha, 2017) returns no text on Bangla; use tessdata_best.
set -e
dir="$(dirname "$0")/../models/tessdata"
mkdir -p "$dir"
for f in ben eng; do curl -fSL -o "$dir/$f.traineddata" "https://github.com/tesseract-ocr/tessdata_best/raw/main/$f.traineddata"; done
curl -fSL -o "$dir/osd.traineddata" "https://github.com/tesseract-ocr/tessdata_fast/raw/main/osd.traineddata"
# Output-format configs (tsv, hocr) ship with the tesseract package.
for c in /usr/share/tesseract-ocr/5/tessdata/configs /opt/homebrew/share/tessdata/configs /usr/local/share/tessdata/configs; do
  [ -d "$c" ] && ln -sfn "$c" "$dir/configs" && break
done
[ -d "$dir/configs" ] || { echo "tesseract configs dir not found: install tesseract first" >&2; exit 1; }
