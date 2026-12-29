FROM python:3.12-slim
WORKDIR /app
COPY flows.toml ./
COPY sql sql
COPY examples examples
COPY lifecycle lifecycle
RUN useradd --create-home app && mkdir -p data outbox && chown app data outbox
USER app
ENV HOST=0.0.0.0 PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["python", "-m", "lifecycle.app"]
