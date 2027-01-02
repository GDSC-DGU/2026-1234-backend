FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /uvx /bin/
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY . .
RUN uv sync --locked --no-dev
ENV PATH="/app/.venv/bin:$PATH"
# root가 아닌 사용자로 실행한다. /app은 root 소유라 서버가 자기 코드를 고칠 수 없다.
RUN useradd --system --no-create-home app
USER app
# exec: 서버가 종료 신호(SIGTERM)를 직접 받아 하던 요청과 DB 연결을 정리하고 꺼지게 한다.
CMD ["sh", "-c", "alembic upgrade head && exec fastapi run app/main.py --port ${PORT:-8000}"]
