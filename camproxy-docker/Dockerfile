FROM python:3.11-slim

WORKDIR /app

COPY app.py /app/app.py

RUN pip install --no-cache-dir pyyaml

CMD ["python", "/app/app.py"]
