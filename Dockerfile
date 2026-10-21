FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
COPY static ./static
# Files can arrive readable only by their owner (mode 600); the app runs as a
# different, non-root user, so make the code readable (never writable) by all.
RUN chmod -R a+rX /app
# Run as a non-root user. `docker run --user "$(id -u):$(id -g)"` overrides this
# so the container can read a kubeconfig that only you can read (mode 600).
RUN useradd --uid 10001 --no-create-home podyard
USER 10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz')"
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]
