FROM python:3.12-slim

WORKDIR /app
COPY . .

ENV PORT=8000
EXPOSE 8000

# DEMO PREVIEW by default; pass -e SIGNSPEAK_API_KEY=s8k_sk_... for LIVE Sign-Speak mode.
CMD ["python3", "server.py"]
