FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PLAYWRIGHT_NO_SANDBOX=false \
    UVICORN_RELOAD=false

WORKDIR /app

# Create a dedicated non-root user for running the API and Chromium
RUN groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid appuser --shell /bin/sh --create-home appuser

# Copy requirements first to leverage Docker cache
COPY requirements.txt .

# Install Python dependencies
RUN pip install --no-cache-dir -r requirements.txt

# Install Playwright Chromium and system dependencies into a shared path readable by appuser
RUN mkdir -p "${PLAYWRIGHT_BROWSERS_PATH}" \
    && playwright install chromium --with-deps \
    && chown -R appuser:appuser "${PLAYWRIGHT_BROWSERS_PATH}"

# Copy the rest of the backend code and hand ownership to appuser
COPY --chown=appuser:appuser . .

USER appuser

# Expose the port the app runs on
EXPOSE 8000

# Note on Chromium sandbox:
# PLAYWRIGHT_NO_SANDBOX defaults to false. Run the container with user namespaces /
# a Playwright-compatible seccomp profile so Chromium keeps its sandbox enabled.
# Only set PLAYWRIGHT_NO_SANDBOX=true if your container runtime cannot support it.
CMD ["gunicorn", "main:app", "--workers", "2", "--worker-class", "uvicorn.workers.UvicornWorker", "--bind", "0.0.0.0:8000"]
