# Models used by DocIntel

## In use

| Purpose | Model | Version / source | Size | Runs on | Where |
|---|---|---|---|---|---|
| Text embeddings (dense, 1024-d, cosine) | `BAAI/bge-m3` | HF snapshot `5617a9f61b02` | 2.2 GB | Worker: GPU if available (fp16), CPU fallback on out-of-memory. API (queries): CPU | `server/embed.py`, `DOCINTEL_EMBED_MODEL` |
| OCR, Bangla | Tesseract `ben` (tessdata_best, LSTM) | tesseract-ocr/tessdata_best `main` | 10.5 MB | CPU | `models/tessdata/ben.traineddata` |
| OCR, English | Tesseract `eng` (tessdata_best, LSTM) | tesseract-ocr/tessdata_best `main` | 14.7 MB | CPU | `models/tessdata/eng.traineddata` |
| Page orientation and script detection | Tesseract `osd` | tesseract-ocr/tessdata_fast `main` | 10.1 MB | CPU | `models/tessdata/osd.traineddata` |

OCR engine: Tesseract 5.5.0, language `ben+eng`, 300 dpi. Download the OCR models with `sh scripts/get_tessdata.sh`.
The Ubuntu `tesseract-ocr-ben` package model is not used: it returns no text on Bangla.

## Not models (rule-based, no weights)

- Keyword search: hashed BM25 sparse vectors (crc32 tokens, Qdrant IDF), `server/embed.py`.
- Layout, tables, headings: PyMuPDF heuristics (`find_tables`, font sizes), `docintel/pdf.py`.
- Image checks for OCR (blank page, unread ink, binarized retry): OpenCV, `docintel/ocr.py`.
- Hybrid fusion: reciprocal rank fusion in Qdrant.

## Not part of this platform

- Answer generation (LLM) and reranking: the platform stops at verified retrieval. Consuming RAG apps call
  `/api/v1/retrieve` and run their own LLM (see `docs/API.md`).

## Embedding benchmark (`scripts/bench_embed.py`, CPU, 2026-12-09)

17 chunks from 11 fixture documents (English and Bangla; digital, scanned, image, Office), 23 queries
(11 direct, 12 paraphrased, cross-lingual EN-BN, and table-cell queries).

| Model | Dim | Params | R@1 | R@3 | MRR | Chunks/s (CPU) | Max input |
|---|---|---|---|---|---|---|---|
| `BAAI/bge-m3` (default) | 1024 | 568M | 1.00 | 1.00 | 1.000 | 4.4 | 8192 tokens |
| `intfloat/multilingual-e5-small` | 384 | 118M | 1.00 | 1.00 | 1.000 | 51.4 | 512 tokens |
| `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | 384 | 118M | 0.91 | 1.00 | 0.957 | 58.5 | 128 tokens |

The set is too small to separate bge-m3 and e5-small. bge-m3 stays the default: a 300-word Bangla chunk exceeds
512 tokens, so e5-small would truncate it. e5-small is the choice on CPU-only machines (12x faster);
set `DOCINTEL_EMBED_MODEL=intfloat/multilingual-e5-small`, `DOCINTEL_EMBED_QUERY_PREFIX="query: "`,
`DOCINTEL_EMBED_DOC_PREFIX="passage: "`, and use a new collection.

## Cached but unused

- `Systran/faster-whisper-small` is in the Hugging Face cache. Audio and video transcription is not part of this build.
