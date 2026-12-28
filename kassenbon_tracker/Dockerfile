ARG BUILD_FROM=python:3.12-slim-bookworm
FROM ${BUILD_FROM}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data \
    PATH="/opt/venv/bin:${PATH}"

RUN set -eux; \
    if command -v apt-get >/dev/null 2>&1; then \
        apt-get update && apt-get install -y --no-install-recommends \
            python3 \
            python3-venv \
            libffi8 \
            libjpeg62-turbo \
            zlib1g \
            tesseract-ocr \
            tesseract-ocr-deu \
            poppler-utils \
            tzdata \
        && rm -rf /var/lib/apt/lists/*; \
    elif command -v apk >/dev/null 2>&1; then \
        apk add --no-cache \
            python3 \
            py3-pip \
            py3-pillow \
            py3-cryptography \
            tesseract-ocr \
            tesseract-ocr-data-deu \
            poppler-utils \
            tzdata \
            gcc \
            musl-dev \
            python3-dev \
            libffi-dev \
            jpeg-dev \
            zlib-dev; \
    else \
        echo "Unsupported base image: neither apt-get nor apk found" >&2; \
        exit 1; \
    fi

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN set -eux; \
    NEED_BUILD_DEPS=0; \
    if command -v apt-get >/dev/null 2>&1; then \
        case "$(uname -m)" in \
            armv7*|armhf*) \
                NEED_BUILD_DEPS=1; \
                apt-get update && apt-get install -y --no-install-recommends \
                    gcc \
                    libc6-dev \
                    libffi-dev \
                    libjpeg62-turbo-dev \
                    zlib1g-dev \
                    pkg-config; \
                ;; \
        esac; \
    fi; \
    python3 -m venv --system-site-packages /opt/venv; \
    /opt/venv/bin/pip install --no-cache-dir --upgrade pip; \
    /opt/venv/bin/pip install --no-cache-dir -r /app/requirements.txt; \
    if [ "$NEED_BUILD_DEPS" = "1" ]; then \
        apt-get purge -y --auto-remove \
            gcc \
            libc6-dev \
            libffi-dev \
            libjpeg62-turbo-dev \
            zlib1g-dev \
            pkg-config; \
        rm -rf /var/lib/apt/lists/*; \
    fi

COPY app /app/app
COPY run.sh /app/run.sh
RUN chmod +x /app/run.sh

LABEL \
    org.opencontainers.image.title="Kassenbon Tracker" \
    org.opencontainers.image.description="Home Assistant App zum Auslesen, Kategorisieren und Auswerten von PDF-Kassenbons." \
    org.opencontainers.image.licenses="MIT"

EXPOSE 8099

CMD ["/app/run.sh"]
