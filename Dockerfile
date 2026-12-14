# ApplyMate server image: one image, two roles (web dashboard and scheduled fetch worker).
FROM python:3.12-slim-bookworm

# WeasyPrint (resume/cover-letter PDFs) needs Pango + HarfBuzz; fonts for the PDF templates.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz0b libharfbuzz-subset0 \
      fonts-dejavu-core fonts-liberation2 ca-certificates tini \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    APPLYMATE_HOME=/app APPLYMATE_STATE_DIR=/state

WORKDIR /app
COPY pyproject.toml README.md ./
COPY applymate ./applymate
RUN pip install .

# Read-only app config (companies, fields, prompts, templates) ships with the image.
COPY config.yaml companies.yaml fields.yaml ./
COPY prompts ./prompts
COPY templates ./templates

# Personal data (database, logins, profiles, uploads, backups) lives only on the /state volume.
RUN useradd --system --uid 10001 --home /state applymate && mkdir -p /state && chown applymate /state
USER applymate
VOLUME ["/state"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=4).status==200 else 1)" || exit 1

ENTRYPOINT ["tini", "--"]
CMD ["applymate", "serve"]
