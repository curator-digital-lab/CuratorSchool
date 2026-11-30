# syntax=docker/dockerfile:1
FROM python:3.12-slim

# Рабочая директория
WORKDIR /app

# Установка зависимостей
COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip pip install --timeout 60 -r requirements.txt

# Копируем только код приложения и шаблоны
COPY app ./app

# Документируем порт контейнера
EXPOSE 8000

# Запуск FastAPI
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]

