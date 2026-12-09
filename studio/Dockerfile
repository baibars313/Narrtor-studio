# ---- 1. build the React app
FROM node:22-alpine AS web
WORKDIR /web
COPY studio/web/package.json studio/web/package-lock.json ./
RUN npm ci
COPY studio/web/ ./
RUN npm run build

# ---- 2. runtime (CUDA comes from the torch wheels; needs NVIDIA Container Toolkit on the host)
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg sox fonts-dejavu-core fonts-noto-core \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml README.md MANIFEST.in ./
COPY qwen_tts ./qwen_tts
RUN pip install --no-cache-dir torch==2.15.0 torchaudio \
 && pip install --no-cache-dir -e . fastapi uvicorn python-multipart httpx pillow
COPY studio ./studio
COPY --from=web /web/dist ./studio/web/dist
ENV STUDIO_HOST=0.0.0.0 STUDIO_PORT=8010 STUDIO_DATA=/data STUDIO_MODEL=/models/Qwen3-TTS-12Hz-1.7B-CustomVoice HF_HOME=/data/hf-cache
EXPOSE 8010
CMD ["python", "-m", "studio.server"]
