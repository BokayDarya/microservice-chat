# Используем легковесный базовый образ Python 3.10 на базе Debian Slim
FROM python:3.10-slim

# Устанавливаем рабочую директорию внутри контейнера
WORKDIR /app

# Сначала копируем файл зависимостей (для эффективного кэширования слоев Docker) и устанавливаем пакеты
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Копируем исходный код приложения FastAPI и фронтенд в контейнер
COPY ./app ./app

# Запускаем ASGI-сервер Uvicorn с поддержкой WebSocket ping/pong keepalive для стабильной работы с мобильных устройств
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--ws-ping-interval", "25", "--ws-ping-timeout", "25"]
