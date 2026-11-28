# RedzSave

Сервис RedzDev для сохранения разрешённых публичных видео. Интерфейс на русском и английском, темы, PWA и локальная история. Backend FastAPI выполняет сетевые запросы, проверяет фактические форматы и выдаёт временный файл через одноразовый URL.

## Локальный запуск

Скопируйте `.env.example` в `.env`. Выполните `docker compose up -d --build` и откройте http://localhost:8000. Контейнер включает frontend, Python, FFmpeg и ffprobe. Том `traffic` сохраняет месячную квоту. Запускайте один экземпляр Uvicorn на каталог данных.

Для разработки установите Python 3.14, Node 24 и FFmpeg с ffprobe. Из корня выполните:

```sh
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
python -m pip install -r backend/requirements.txt
python -m uvicorn backend.main:app --port 8000 --no-access-log
```

Во втором терминале выполните `cd frontend`, `npm ci`, `npm run dev`. Для локального запуска можно задать абсолютные пути к бинарникам через `FFMPEG` и `FFPROBE`. В production разделённый frontend читает `VITE_API_BASE` при сборке. Задайте HTTPS-origin без /api и добавьте origin интерфейса в `CORS_ORIGINS` backend.

## Источники и ограничения

Включены Pinterest и VK Клипы. Для Pinterest требуется разрешение источника или запись pinterest/ID в REDZSAVE_APPROVED_POSTS. VK Клипы проверяет флаг can_download для конкретного ролика. MDN и Wikimedia Commons доступны во внутреннем тестовом режиме.

Один worker, до шести ожидающих задач, три активные задачи на клиента, 120 запросов на клиента в минуту. По умолчанию 100 МБ на файл, до 600 секунд видео, 180 секунд на этап, 300 секунд на получение результата. Общий бюджет 3 ГБ в месяц UTC. В бюджет резервируется весь ответ перед передачей, включая отменённую передачу. Готовые файлы и служебные данные удаляются после передачи, отмены, ошибки и истечения срока. Для большого числа пользователей однопроцессная очередь потребует другой архитектуры.

## API

1. Отправьте JSON с полем `url` на `POST /api/jobs`.
2. Запрашивайте `GET /api/jobs/{id}` до состояния `options` или `error`.
3. Передайте один из полученных идентификаторов в поле `option` на `POST /api/jobs/{id}/prepare`.
4. В состоянии `ready` получите `GET /api/jobs/{id}/file`. Отмена — `DELETE /api/jobs/{id}`.

Идентификатор задачи — временный секрет предъявителя. Не включайте пути к задачам в публичные журналы доступа. Разворачивайте backend за HTTPS и доверяйте заголовкам прокси только от своего reverse proxy.

## Обновление

Выполните `python -m unittest discover -s tests -v`, затем `npm ci && npm run build` в frontend. При смене yt-dlp или FFmpeg повторите реальное скачивание лицензированного файла. В рабочей копии сервера примените `git pull --ff-only` и `docker compose up -d --build`. Храните том данных при обновлении. Порядок облачной публикации и ограничения нулевого бюджета описаны в [инструкции для Netlify, Render и Oracle](docs/hosting.md).

[Публикация на Netlify и Render, альтернатива на Oracle и бесплатные лимиты](docs/hosting.md).

