FROM python:3.11-slim
WORKDIR /app
COPY src/ ./src/
COPY requirements.txt ./
RUN mkdir -p /data
ENV PYTHONPATH=/app/src \
    HOST=0.0.0.0 \
    PORT=8765 \
    CITEREADY_DB_PATH=/data/citeready.db \
    ALLOW_PRIVATE_NETWORKS=0 \
    CITEREADY_REQUIRE_ENTITLEMENT=1
EXPOSE 8765
CMD ["python3", "-m", "citeready", "serve"]
