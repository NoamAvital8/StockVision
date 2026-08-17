FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/workspace \
    STOCKVISION_PROJECT_ROOT=/workspace \
    STOCKDATA_DIR=/workspace/stockdata \
    PIP_DEFAULT_TIMEOUT=300 \
    PIP_RETRIES=10

WORKDIR /app

RUN python -m pip install --no-cache-dir --upgrade "pip>=25.2"

ENV PIP_RESUME_RETRIES=20

# The service performs CPU inference. Installing PyTorch from its official CPU
# index avoids several gigabytes of unused CUDA runtime libraries. Keeping this
# large wheel in its own layer prevents a later PyPI retry from downloading it
# again.
ARG TORCH_CPU_VERSION=2.13.0+cpu
RUN pip install --no-cache-dir \
        --timeout 300 \
        --retries 10 \
        --index-url https://download.pytorch.org/whl/cpu \
        "torch==${TORCH_CPU_VERSION}"

COPY stockvision_landing/web/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir \
        --timeout 300 \
        --retries 10 \
        -r requirements.txt

RUN groupadd --system stockvision \
    && useradd --system --gid stockvision --create-home stockvision \
    && mkdir -p /app/instance /workspace \
    && chown -R stockvision:stockvision /app /workspace

COPY --chown=stockvision:stockvision stockvision_landing/web/main.py ./main.py
COPY --chown=stockvision:stockvision stockvision_landing/web/website ./website
COPY stockvision_landing/web/seed ./seed

# The live prediction service imports feature/model helpers from the repository
# root. Copying the small root Python set keeps those transitive imports intact.
COPY --chown=stockvision:stockvision *.py /workspace/
COPY --chown=stockvision:stockvision \
    stocks.txt \
    20_more_symbols.txt \
    symbol_sectors.csv \
    feature_columns.json \
    /workspace/
COPY --chown=stockvision:stockvision model_artifacts /workspace/model_artifacts
COPY --chown=stockvision:stockvision stockdata /workspace/stockdata

USER stockvision

EXPOSE 5000

HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/status', timeout=4).read()" || exit 1

CMD ["python", "main.py", "--port", "5000"]
