FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1
WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY sample ./sample

EXPOSE 5000
# 会话保存在内存中，必须单 worker
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "1", "app.server:app"]
