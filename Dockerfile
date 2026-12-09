FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-spa tesseract-ocr-eng && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN mkdir -p /app/data /app/static/products
ENV PORT=8080 DATA_FILE=/app/data/catalog.json MEDIA_DIR=/app/static/products
EXPOSE 8080
CMD ["python", "app.py"]
