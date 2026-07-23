ARG PYTHON_IMAGE=docker.1ms.run/library/python:3.12-alpine3.20
FROM ${PYTHON_IMAGE}

RUN apk add --no-cache tini \
    && addgroup -S deploy-console \
    && adduser -S -G deploy-console deploy-console

COPY scripts/requirements.txt /tmp/imctl-requirements.txt
RUN pip install --no-cache-dir --disable-pip-version-check -r /tmp/imctl-requirements.txt \
    && rm -f /tmp/imctl-requirements.txt

COPY deploy/console/app /app/app
COPY deploy/console/static /app/static

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    IM_DEPLOY_WORKSPACE=/workspace \
    DEPLOY_CONSOLE_PORT=8099 \
    HOME=/tmp \
    DOCKER_CONFIG=/tmp/.docker

WORKDIR /workspace
EXPOSE 8099
USER deploy-console

ENTRYPOINT ["/sbin/tini", "--"]
CMD ["python", "/app/app/server.py"]
