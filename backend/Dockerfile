FROM python:3.12-alpine3.23 AS build
WORKDIR /build
COPY pyproject.toml .
COPY app app
RUN python -m venv /venv && /venv/bin/pip install --no-cache-dir .

FROM python:3.12-alpine3.23
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 VERITYGRID_DATABASE_URL=sqlite:////data/veritygrid.db
WORKDIR /app
COPY --from=build /venv /venv
ENV PATH="/venv/bin:${PATH}"
RUN apk upgrade --no-cache && adduser -D -H -u 10001 gateway \
    && mkdir /data && chown gateway /data
COPY alembic.ini .
COPY migrations migrations
USER 10001
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=4s --start-period=15s --retries=5 CMD ["python","-c","import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]
