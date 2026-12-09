# Full setup

Pick your OS below. After setup, see [RUN.md](RUN.md) for hot reload, settings and tests.

Requirements on every OS:
- Python 3.14
- Node.js 20 or newer
- Tesseract 5
- LibreOffice
- Docker (Postgres, Redis, Qdrant)

An NVIDIA GPU is optional. Without one, embedding runs on the CPU, which is slower.

Only Linux has been tested (Ubuntu 26.04, RTX 3050). The Mac and Windows steps are untested.

---

## Linux (Ubuntu)

### 1. System packages

```sh
sudo apt update
sudo apt install -y python3 python3-venv python3-pip tesseract-ocr fonts-noto-core \
  libreoffice-core libreoffice-writer libreoffice-calc libreoffice-impress curl git
```

Docker with the compose plugin. Skip this if `docker compose version` already works.

```sh
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER"   # then log out and back in
```

Node.js. Skip this if `node --version` already shows 20 or newer.

```sh
curl -fsSL https://deb.nodesource.com/setup_lts.x | sudo -E bash -
sudo apt install -y nodejs
```

GPU only: install the driver with `sudo ubuntu-drivers install`, reboot, then check it with `nvidia-smi`.

### 2. Project dependencies

```sh
cd /data2/AI_Vector
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
sh scripts/get_tessdata.sh
(cd web && npm install && npm run build)
```

`get_tessdata.sh` downloads the Bangla and English OCR models into `models/tessdata`.

### 3. Embedding model

This is a one-time download of about 2.3 GB. If you skip it, the worker downloads the model on the first upload.

```sh
.venv/bin/python -c "from huggingface_hub import snapshot_download; snapshot_download('BAAI/bge-m3')"
```

### 4. Databases, check, run

```sh
docker compose up -d
docker compose ps                     # all three should show "running"
.venv/bin/python -c "import torch; print('cuda', torch.cuda.is_available())"
.venv/bin/python -m pytest -q tests
scripts/run.sh
```

Open http://127.0.0.1:8000.

---

## macOS

Apple Silicon and Intel both work. Embedding runs on the CPU, because the default device has no Apple GPU (MPS) support.

### 1. System packages

Install [Homebrew](https://brew.sh) first. Then:

```sh
brew install python@3.14 node tesseract
brew install --cask docker libreoffice
```

Open Docker Desktop once so the Docker engine starts.

`soffice` must be on PATH, because the worker calls it by that name:

```sh
sudo ln -sf /Applications/LibreOffice.app/Contents/MacOS/soffice /usr/local/bin/soffice
soffice --version
```

### 2. Project dependencies

Run these from the project folder:

```sh
python3.14 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
sh scripts/get_tessdata.sh
(cd web && npm install && npm run build)
```

### 3. Bangla font for PDF export

```sh
mkdir -p models/fonts
curl -fSL -o models/fonts/NotoSansBengali-Regular.ttf \
  https://github.com/notofonts/notofonts.github.io/raw/main/fonts/NotoSansBengali/hinted/ttf/NotoSansBengali-Regular.ttf
```

### 4. Embedding model, databases, run

```sh
.venv/bin/python -c "from huggingface_hub import snapshot_download; snapshot_download('BAAI/bge-m3')"
docker compose up -d
.venv/bin/python -m pytest -q tests
scripts/run.sh
```

Open http://127.0.0.1:8000.

---

## Windows 10/11

Run all commands in **PowerShell**, from the project folder.

### 1. System packages

```powershell
winget install -e --id Python.Python.3.14
winget install -e --id OpenJS.NodeJS.LTS
winget install -e --id Docker.DockerDesktop
winget install -e --id TheDocumentFoundation.LibreOffice
winget install -e --id UB-Mannheim.TesseractOCR
```

Add Tesseract and LibreOffice to PATH. This applies to new terminals, so close PowerShell and open a new one afterwards.

```powershell
[Environment]::SetEnvironmentVariable("Path", $env:Path + ";C:\Program Files\Tesseract-OCR;C:\Program Files\LibreOffice\program", "User")
```

Then check that each tool works:

```powershell
tesseract --version
soffice --version
docker --version
```

Start Docker Desktop and wait until it shows "Engine running".

### 2. Project dependencies

```powershell
py -3.14 -m venv .venv
.venv\Scripts\python -m pip install --upgrade pip
.venv\Scripts\pip install -r requirements.txt
cd web; npm install; npm run build; cd ..
```

On Windows, pip installs the **CPU** build of torch. To use an NVIDIA GPU, reinstall torch with the CUDA command from https://pytorch.org/get-started/locally/, keeping version 2.15.0.

### 3. OCR models and Bangla font

`get_tessdata.sh` is a shell script, so on Windows download the files directly:

```powershell
$t = "models\tessdata"; New-Item -ItemType Directory -Force $t, models\fonts | Out-Null
foreach ($f in "ben","eng") { Invoke-WebRequest "https://github.com/tesseract-ocr/tessdata_best/raw/main/$f.traineddata" -OutFile "$t\$f.traineddata" }
Invoke-WebRequest "https://github.com/tesseract-ocr/tessdata_fast/raw/main/osd.traineddata" -OutFile "$t\osd.traineddata"
Copy-Item -Recurse -Force "C:\Program Files\Tesseract-OCR\tessdata\configs" "$t\configs"
Invoke-WebRequest "https://github.com/notofonts/notofonts.github.io/raw/main/fonts/NotoSansBengali/hinted/ttf/NotoSansBengali-Regular.ttf" -OutFile models\fonts\NotoSansBengali-Regular.ttf
```

### 4. Embedding model and databases

```powershell
.venv\Scripts\python -c "from huggingface_hub import snapshot_download; snapshot_download('BAAI/bge-m3')"
docker compose up -d
.venv\Scripts\python -m pytest -q tests
```

### 5. Run

`scripts/run.sh` is a shell script. On Windows, start the worker and the API in two PowerShell windows instead:

```powershell
# window 1: worker
.venv\Scripts\celery -A server.tasks worker --pool=solo --loglevel=info

# window 2: API (also serves the built UI)
.venv\Scripts\uvicorn server.api:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000.

Settings are environment variables. In PowerShell, set them before starting the worker and the API:

```powershell
$env:DOCINTEL_ADMIN_TOKEN = "change-me"
$env:DOCINTEL_SHARING = "1"
```

---

## Connection settings (all OS)

These are the defaults that match `docker-compose.yml`. Change them only if your services run elsewhere.

| Variable | Default |
|---|---|
| `DOCINTEL_PG_DSN` | `postgresql://docintel:docintel@127.0.0.1:5432/docintel` |
| `DOCINTEL_REDIS_URL` | `redis://127.0.0.1:6379/0` |
| `DOCINTEL_QDRANT_URL` | `http://127.0.0.1:6333` |
| `DOCINTEL_DATA_DIR` | `./data` (uploaded files and extraction results) |
| `DOCINTEL_TESSDATA` | `models/tessdata` when it holds `ben.traineddata`, otherwise the system default |

The API creates and migrates its tables automatically when it starts.

**Security:** the Postgres password `docintel` is for local use only. The ports listen on 127.0.0.1 only. Before exposing this machine, change the password in both `docker-compose.yml` and `DOCINTEL_PG_DSN`.
