# One image for every node; docker-compose.yml decides which node a container runs.
FROM python:3.11-slim

# iproute2: `ip` and `tc`, so the relay can shape its WAN link with netem
RUN apt-get update && apt-get install -y --no-install-recommends iproute2 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY hftsim hftsim
COPY dashboard dashboard
COPY .streamlit .streamlit
COPY run.py .
COPY data data
# synthetic market if no capture was copied in
RUN [ -f data/quotes.csv ] || python -m hftsim.datagen

ENV PYTHONUNBUFFERED=1
