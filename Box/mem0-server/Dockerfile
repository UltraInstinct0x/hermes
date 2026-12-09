FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .

# Install torch CPU-only first (keeps image lean on ARM), then the rest
RUN pip install --no-cache-dir "torch>=2.4" torchvision --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir -r requirements.txt

# Patch the installed mem0ai 2.2.1 (patches/apply_mem0_patches.py says what and why).
# Fails the build when mem0ai is another version or an anchor no longer matches.
COPY patches/ patches/
RUN python patches/apply_mem0_patches.py

COPY . .

EXPOSE 8000

ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
