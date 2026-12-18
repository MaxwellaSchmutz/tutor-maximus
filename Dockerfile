FROM python:3.14-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 TUTOR_HOST=0.0.0.0 TUTOR_PORT=8765 TUTOR_DATA_DIR=/app/data
WORKDIR /app
COPY requirements.txt requirements.lock ./
RUN pip install --no-cache-dir -r requirements.txt && groupadd -g 10001 tutor && useradd -u 10001 -g tutor -M tutor
COPY tutor ./tutor
COPY web ./web
COPY python_tutor.py python_tutor.html app.py policy.json policy_reference.py learning_reference.py ./
RUN mkdir /app/data && chown -R tutor:tutor /app
USER tutor
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/health',timeout=3)"
CMD ["python", "app.py"]
