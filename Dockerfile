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

# LOG-677: своя расшифровка голоса — отдельная программа asr/ (GPL-3.0-or-later) на TinyASR. Источники официальные и
# закреплены: Rust — образ Docker Hub по digest; libopus — архив xiph.org (сумма из SHA256SUMS.txt сайта); исходники
# TinyASR — коммит github.com/dkaraush/tinyasr (git сверяет содержимое с хешем коммита); крейты — по Cargo.lock; модель —
# ревизия huggingface.co/TelegramMessenger/TinyASR по sha256. Рядом с программой в образе лежат её полные исходники и
# лицензии: этого требует GPL.
FROM rust:1.101-bookworm@sha256:2c873f08f668851095c2df73442a1a3097ba696d5a3ad46b05b52b69cf6b2e19 AS asr
ADD --checksum=sha256:6ffcb593207be92584df15b32466ed64bbec99109f007c82205f0194572411a1 \
    https://downloads.xiph.org/releases/opus/opus-1.6.1.tar.gz /tmp/opus.tar.gz
ADD --checksum=sha256:5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53 \
    https://huggingface.co/TelegramMessenger/TinyASR/resolve/fd84d0d9d53869464859e521b7e783ddae89f056/models/en-ru-uk.tzf.gz /tmp/model/en-ru-uk.tzf.gz
ADD --checksum=sha256:4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13 \
    https://huggingface.co/TelegramMessenger/TinyASR/resolve/fd84d0d9d53869464859e521b7e783ddae89f056/models/silero_vad.onnx.gz /tmp/model/silero_vad.onnx.gz
ARG TINYASR_COMMIT=8bdecc4d2bdd3eb53f3c7961372f8b102ea86dd0
# Только src/ и лицензии: в репозитории ещё больше гигабайта моделей для других языков
RUN set -eu; git init -q /tmp/tinyasr; cd /tmp/tinyasr; \
    git remote add origin https://github.com/dkaraush/tinyasr.git; \
    git config remote.origin.promisor true; git config remote.origin.partialclonefilter blob:none; \
    git fetch -q --depth 1 --filter=blob:none origin "$TINYASR_COMMIT"; \
    git sparse-checkout set --no-cone '/src/' '/include/' '/Cargo.toml' '/LICENSE' '/LICENSE-EXCEPTION.md'; \
    git checkout -q "$TINYASR_COMMIT"; test "$(git rev-parse HEAD)" = "$TINYASR_COMMIT"; rm -rf .git
RUN set -eu; mkdir /tmp/opus; tar -xzf /tmp/opus.tar.gz -C /tmp/opus --strip-components=1; cd /tmp/opus; \
    ./configure --quiet --disable-shared --enable-static --disable-doc --disable-extra-programs CFLAGS="-O2 -fPIC"; \
    make -s -j"$(nproc)"; test -s .libs/libopus.a
COPY asr /build/asr
RUN set -eu; mv /tmp/tinyasr /build/asr/tinyasr; cd /build/asr; \
    OPUS_LIB_DIR=/tmp/opus/.libs cargo build --release --locked; \
    mkdir -p /out/source; cp target/release/vetka-asr /out/; gunzip -c /tmp/model/en-ru-uk.tzf.gz > /out/en-ru-uk.tzf; \
    gunzip -c /tmp/model/silero_vad.onnx.gz > /out/silero_vad.onnx; cp tinyasr/LICENSE /out/LICENSE; \
    cp LICENSES.md /out/; cp /tmp/opus/COPYING /out/LICENSE-opus; cp tinyasr/LICENSE-EXCEPTION.md /out/; \
    cargo vendor --locked vendor >/dev/null 2>&1; cp /tmp/opus.tar.gz /out/source/opus-1.6.1.tar.gz; rm -rf target; \
    tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -cf - -C /build asr | gzip -n > /out/source/vetka-asr.tar.gz; \
    chmod -R a+rX /out

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ARG SOURCE_DATE_EPOCH
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY --from=fetch /out/caddy /out/cloudflared /usr/local/bin/
COPY --from=asr /out /opt/vetka-asr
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
