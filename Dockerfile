FROM python:3.12-slim-bookworm@sha256:782412e85d0f0984994c290652577d4018aff08145c85b262bb63dc0c7522254 AS runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml requirements.lock ./
COPY kpi_recorder ./kpi_recorder
RUN pip install --no-cache-dir -c requirements.lock . && useradd --create-home --uid 10001 recorder \
    && mkdir /data && chown recorder:recorder /data
USER recorder
EXPOSE 8080
CMD ["uvicorn", "kpi_recorder.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]

FROM runtime AS test
USER root
RUN pip install --no-cache-dir -c requirements.lock '.[dev]'
COPY tests ./tests
USER recorder
CMD ["pytest", "-q", "-p", "no:cacheprovider"]
