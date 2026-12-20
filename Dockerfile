# Образ защищённой машины vetka для Google Confidential Space (LOG-26 этап 13).
#
# Собирается только из открытого ядра (этот репозиторий), воспроизводимо: базовый образ и бинари закреплены по
# sha256, зависимости Python — по хешам из requirements.lock. Закрытых текстов поведения, ключей и .env внутри нет:
# машина получает их по аттестации (logbot/boot.py). Хеш набора закрытых текстов входит в образ через открытый
# logbot/behavior.lock, поэтому digest образа фиксирует и код, и версию текстов.
#
# Сборка и сравнение digest двух сборок — .github/workflows/image.yml; локально — scripts/reproduce-image.sh.
# Закреплённые версии сверены 2026-12-13: python:3.12-slim (index digest Docker Hub), Caddy v2.11.9 (sha256
# посчитан по архиву релиза, sha512 совпал с caddy_2.11.9_checksums.txt), cloudflared 2026.12.0 (sha256 из релиза).

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS fetch
ADD --checksum=sha256:5b8cb7faf8726a2028ad96a66e54e6e81e8f361bc6175e5d22bbd997cc5177fb \
    https://github.com/caddyserver/caddy/releases/download/v2.11.9/caddy_2.11.9_linux_amd64.tar.gz /tmp/caddy.tar.gz
ADD --checksum=sha256:55a73f40dfac9bee4a3bde83d8e8ff9364ba35816c4921adca949dc4fb9ba3ef \
    https://github.com/cloudflare/cloudflared/releases/download/2026.12.0/cloudflared-linux-amd64 /out/cloudflared
RUN tar -xzf /tmp/caddy.tar.gz -C /out caddy && chmod 0755 /out/caddy /out/cloudflared

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ARG SOURCE_DATE_EPOCH
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY --from=fetch /out/caddy /out/cloudflared /usr/local/bin/
COPY requirements.lock /app/requirements.lock
RUN pip install --no-compile --no-deps --require-hashes -r /app/requirements.lock
COPY pyproject.toml LICENSE README.md /app/
COPY logbot /app/logbot
COPY deploy/Caddyfile.tee /app/deploy/Caddyfile.tee
COPY scripts/entrypoint.sh /app/scripts/entrypoint.sh

# Launcher Confidential Space открывает наружу только объявленные порты: 443 (сайт) и 80 (сертификат, редирект).
# 8787 (бот) и 8788 (админка) слушают 127.0.0.1 и не объявляются.
EXPOSE 80/tcp 443/tcp

# Политика запуска: через metadata машины можно задать только несекретные переменные из этого списка.
# GOOGLE_CLIENT_ID и все секреты сюда не входят: их машина берёт из Secret Manager ключевого проекта. PICKER_API_KEY —
# браузерный ключ Picker: он и так виден на странице выбора файлов, его защищает ограничение по referrer.
LABEL "tee.launch_policy.allow_env_override"="OWNER_TELEGRAM_ID,PUBLIC_HOST,PUBLIC_HOST_OLD,KEEPER_URL,TZ_NAME,ADMIN_HOST,VETKA_KEY_PROJECT,VETKA_KEY_PROJECT_NUMBER,VETKA_GCP_REGION,VETKA_SNAPSHOT_MINUTES,TELEGRAM_OLD_BOT,MAIL_FROM,PICKER_API_KEY,OWNER_GUEST_RESET,VETKA_CARD_ROLLBACK"
LABEL "tee.launch_policy.allow_mount_destinations"="/run/vetka"
LABEL "tee.launch_policy.log_redirect"="always"
LABEL "tee.launch_policy.allow_cmd_override"="false"

ENTRYPOINT ["/app/scripts/entrypoint.sh"]
