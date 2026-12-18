# AI-секретарь HW7 · LITE

## Локальный запуск на Windows

Нужны Python 3.12, Node.js 24, FFmpeg и FFprobe в PATH. В корне выбранной версии выполните:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r backend/requirements-lock.txt
Set-Location backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Во втором терминале в корне той же версии:

```powershell
Set-Location frontend
npm ci
npm run dev
```

Откройте `http://127.0.0.1:5173` и зарегистрируйтесь. Локальная конфигурация использует SQLite и работает без платного AI. Для тестов служат заглушки.

```powershell
# Из папки backend
..\.venv\Scripts\python.exe -m pytest -q
# Из папки frontend
npm run build
```
