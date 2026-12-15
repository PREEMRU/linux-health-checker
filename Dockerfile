FROM python:3.12-slim
WORKDIR /app
COPY src/linux_health_checker/ ./linux_health_checker/
COPY deploy/container.toml ./linux_health_checker/config.toml
ENV LINUX_HEALTH_CHECKER_STATE_DIR=/var/lib/linux-health-checker
RUN mkdir -p "$LINUX_HEALTH_CHECKER_STATE_DIR" && chown 65532:65532 "$LINUX_HEALTH_CHECKER_STATE_DIR"
USER 65532:65532
ENTRYPOINT ["python", "-B", "-m", "linux_health_checker"]
