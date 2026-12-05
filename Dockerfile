# Python 3.12: every pinned dependency (incl. spaCy/Presidio) ships wheels for it.
# Base image pinned by digest (python:3.12-slim) so rebuilds are identical.
FROM python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Install the full lock (every transitive package pinned) first, so this layer
# is cached between code changes. requirements.txt = direct dependencies only.
COPY requirements.txt requirements.lock ./
RUN pip install --no-deps -r requirements.lock && pip check

COPY . .

# Run as a non-root user. The upload folder is created here so the named
# volume mounted on it inherits the right owner.
RUN useradd --create-home appuser && mkdir -p /app/data/audio_uploads && chown -R appuser /app
USER appuser

EXPOSE 8000 8501
CMD ["uvicorn", "src.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
