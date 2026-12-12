# The build context is the root of the idemptx repository (see compose.yaml), so that the example runs the idemptx
# of this checkout. In your own project, install idemptx from PyPI instead: see "Use it in your own project" in
# README.md.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

# idemptx from this checkout, with the FastAPI and redis-py versions it allows, and uvicorn to serve the app.
COPY pyproject.toml README.md /idemptx/
COPY src /idemptx/src
RUN pip install /idemptx 'uvicorn>=0.30'

WORKDIR /app
COPY examples/payments/app.py ./

RUN useradd --system --no-create-home app
USER app

EXPOSE 8000
# One process: the fake provider keeps its ledger in memory (see README.md). idemptx itself works across processes.
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
