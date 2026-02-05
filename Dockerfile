FROM python:3.11-slim

# Install build tools for various ecosystems
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    git \
    make \
    cmake \
    gcc \
    g++ \
    pkg-config \
    nodejs \
    npm \
    maven \
    gradle \
    rustc \
    cargo \
    golang \
    python3-dev \
    python3-pip \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /vibeb

COPY vibeb.py .

RUN pip install --no-cache-dir requests tqdm python-magic

ENTRYPOINT ["python3", "vibeb.py"]
