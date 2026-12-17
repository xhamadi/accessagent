# AccessAgent web app, built for a Hugging Face Docker Space (works with plain Docker too).
#
#   docker build -t accessagent .
#   docker run -p 7860:7860 -e GEMINI_API_KEY=... accessagent
#
# Hugging Face builds this file itself; nothing here needs Docker on your own machine.
# Secrets (GEMINI_API_KEY) are never part of the image: set them as Space secrets, which arrive
# as environment variables and override the defaults below.

FROM python:3.11-slim

# --- System setup (as root) --------------------------------------------------------------
# Browsers go to a shared folder, readable by the non-root user below.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /opt/accessagent

# Playwright's own Node.js helper needs libatomic, which the slim image does not include.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && rm -rf /var/lib/apt/lists/*

# Patched packaging tools: the base image's setuptools has known vulnerabilities.
RUN pip install --upgrade pip setuptools

# Install the package (cached as long as pyproject.toml and src/ do not change).
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install .

# Playwright's bundled Chromium plus the system libraries it needs (this is why the image is
# built as root). The version always matches the installed `playwright` package.
RUN python -m playwright install --with-deps chromium

# Default settings: .env.example is complete and contains no secrets. Space secrets and
# variables are environment variables, and environment variables win over this file.
COPY .env.example ./.env

# --- Run as a non-root user ----------------------------------------------------------------
# Hugging Face runs Docker Spaces with user ID 1000; the scanner browser never runs as root.
RUN useradd --create-home --uid 1000 user \
    && mkdir -p /home/user/data \
    && chown -R user:user /home/user/data
USER user

# Scan history, reports and the LLM cache live in the user's home (writable). Free Spaces lose
# them on restart; with Hugging Face persistent storage (mounted at /data), set these three as
# Space variables pointing under /data. BROWSER_CHANNEL empty = Playwright's bundled Chromium.
ENV HOME=/home/user \
    DATABASE_PATH=/home/user/data/accessagent.db \
    DATA_DIR=/home/user/data/scans \
    LLM_CACHE_DIR=/home/user/data/llm-cache \
    BROWSER_CHANNEL= \
    LOG_LEVEL=INFO

EXPOSE 7860

# The app answers {"status": "ok"} on /healthz. Uses Python, because the slim image has no curl.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:7860/healthz', timeout=4); sys.exit(0)" || exit 1

# 0.0.0.0 so the platform's proxy can reach the app; 7860 is the Hugging Face default port.
CMD ["accessagent", "serve", "--host", "0.0.0.0", "--port", "7860"]
