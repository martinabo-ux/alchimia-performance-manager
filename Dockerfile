FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# librerie di sistema per WeasyPrint (generazione PDF)
RUN apt-get update && apt-get install -y --no-install-recommends \
      libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz0b libharfbuzz-subset0 fonts-inter fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
RUN useradd -m alchimia && mkdir -p /app/data && chown -R alchimia /app
USER alchimia
EXPOSE 8000
CMD ["python", "-m", "app.cli", "serve", "--port", "8000"]
