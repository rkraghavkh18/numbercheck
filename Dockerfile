# NumberCheck in a container. Publish the port to this computer only:
#
#   docker build -t numbercheck .
#   docker run --rm -it -p 127.0.0.1:8717:8717 --read-only --tmpfs /tmp --cap-drop ALL \
#     --security-opt no-new-privileges numbercheck
#
# Checks are gone when the container stops. To keep them, add: -v numbercheck:/data

# Base images are pinned by digest, so a moved tag can't change what gets built.
FROM python:3.13-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS build
COPY --from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /bin/
ENV UV_PYTHON_DOWNLOADS=0 UV_COMPILE_BYTECODE=1 UV_NO_CACHE=1
WORKDIR /app

# The locked packages first, in their own layer, so a change to the source doesn't install them again.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY README.md LICENSE ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

# Only the finished environment. It belongs to root, so the running user can't change the program.
FROM python:3.13-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f
RUN useradd --uid 1000 --create-home check && install -d -o check -g check -m 700 /data
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" NUMBERCHECK_HOME=/data PYTHONUNBUFFERED=1
USER 1000:1000
WORKDIR /data
VOLUME /data
EXPOSE 8717
ENTRYPOINT ["numbercheck"]
CMD ["serve", "--in-container"]
