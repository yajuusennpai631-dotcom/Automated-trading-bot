FROM python:3.12-slim

WORKDIR /app

# 標準ライブラリのみで動くため pip install は不要
COPY bot.py server.py exchanges.py config.json ./

# 非rootで実行する（状態保存先も書けるようにしておく）
RUN useradd --create-home appuser && mkdir -p /app/output \
    && chown -R appuser:appuser /app
USER appuser

# Railway が PORT 環境変数を渡す。ローカルでも PORT 指定で起動できる
ENV PORT=8080
ENV PYTHONMALLOC=malloc MALLOC_ARENA_MAX=2 PYTHONDONTWRITEBYTECODE=1
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8080')+'/health', timeout=3)"

CMD ["python", "bot.py", "serve", "--no-browser"]
