#!/usr/bin/env bash
# Запуск бота и мини-приложения: http://127.0.0.1:8000
set -euo pipefail
cd "$(dirname "$0")"
[ -d backend/.venv ] || { python3 -m venv backend/.venv; backend/.venv/bin/pip install -r backend/requirements.txt; }
[ -d miniapp/dist ] || (cd miniapp && npm ci && npm run build)
mkdir -p backend/tessdata
for lang in rus uzb eng; do  # словари для чтения фото чеков, 15 МБ
  file=backend/tessdata/$lang.traineddata
  [ -s "$file" ] || { curl -sSfL -o "$file.part" "https://github.com/tesseract-ocr/tessdata_fast/raw/main/$lang.traineddata" && mv "$file.part" "$file"; } || echo "Словарь $lang не скачался, фото чеков читаться не будут"
done
cd backend
.venv/bin/alembic upgrade head
exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "${PORT:-8000}"
