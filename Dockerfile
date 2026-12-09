FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# System libraries for PySide6 (Qt6 X11/OpenGL), pyodbc, healthcheck curl, and noVNC desktop
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    fluxbox \
    fonts-dejavu-core \
    libdbus-1-3 \
    libegl1 \
    libfontconfig1 \
    libgl1 \
    libglib2.0-0 \
    libnss3 \
    libx11-6 \
    libxcb-cursor0 \
    libxcb-icccm4 \
    libxcb-image0 \
    libxcb-keysyms1 \
    libxcb-randr0 \
    libxcb-render-util0 \
    libxcb-shape0 \
    libxcb-xfixes0 \
    libxcb-xinerama0 \
    libxi6 \
    libxkbcommon-x11-0 \
    libxrender1 \
    libxtst6 \
    novnc \
    unixodbc \
    unixodbc-dev \
    websockify \
    x11vnc \
    xvfb \
    && rm -rf /var/lib/apt/lists/*

COPY requirements-docker.txt /app/requirements-docker.txt
RUN pip install --upgrade pip && pip install --no-cache-dir -r /app/requirements-docker.txt

COPY . /app

RUN sed -i 's/\r$//' /app/docker-entrypoint.sh && chmod +x /app/docker-entrypoint.sh

EXPOSE 6080 5900 8000

ENTRYPOINT ["/app/docker-entrypoint.sh"]
