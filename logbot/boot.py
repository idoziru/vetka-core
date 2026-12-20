"""Супервизор защищённой машины (LOG-26 этап 13): `python -m logbot.boot`, только из entrypoint образа.

На обычном сервере не запускается (без `VETKA_CONFIDENTIAL=1` — отказ); бот там стартует прежним
`python -m logbot.main`. Порядок старта в машине:
1. аренда `lease.json` в бакете ключевого проекта — вторая копия ждёт срока чужой аренды и выходит с ошибкой;
2. `behavior/<хеш tree из behavior.lock>.tar` из бакета → tmpfs, сверка с открытым `behavior.lock`
   (`behavior.verify`): закрытые тексты должны лежать на месте до импорта модулей бота, поэтому этот модуль их не
   импортирует. Имя объекта — по хешу набора: у владельца в бакете право только создавать объекты, без перезаписи,
   и каждая версия образа берёт ровно свои тексты;
3. состояние из последнего снимка или однократного переноса с прежнего сервера (`snapshot.py`);
4. секреты из Secret Manager в окружение дочерних процессов; одноимённые переменные из окружения контейнера
   отбрасываются: `GOOGLE_CLIENT_ID` и `GOOGLE_CLIENT_SECRET` берутся только из Secret Manager ключевого проекта;
5. дочерние процессы: Caddy (443 → 127.0.0.1:8787), cloudflared (только при секрете `tunnel-token`) и бот.

Дальше: снимок раз в `VETKA_SNAPSHOT_MINUTES` (5) и продление аренды раз в минуту. SIGTERM (остановка машины,
выкладка) → SIGTERM боту → снимок → остановка остальных → выход 0. Выход бота или Caddy → снимок и выход с ошибкой;
перезапуск контейнера делает launcher (`tee-restart-policy=Always`). Перехват аренды → остановка без снимка.
Падение cloudflared — только запись в журнал: без админки бот работает.

Журнал — этапы, типы ошибок и коды выхода, без значений секретов и путей данных людей.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import signal
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import aiohttp

from . import behavior, snapshot, tee

log = logging.getLogger("logbot.boot")

CADDYFILE = Path(__file__).resolve().parents[1] / "deploy" / "Caddyfile.tee"
# Ключи бота живут только внутри машины (файлы в каталоге данных, попадают в снимки); из окружения не принимаются
DROP_ENV = frozenset(tee.SECRETS.values()) | {"DRIVE_TOKEN_KEY", "METRICS_KEY", "ADMIN_SESSION_KEY"}
OPTIONAL_SECRETS = frozenset({"telegram-bot-token-day"})  # LOG-62: нет доступа — старт продолжается без него
_HOST = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")


def behavior_object() -> str:
    """`behavior/<tree>.tar`, где tree — итоговый хеш открытого `behavior.lock` образа."""
    return f"behavior/{behavior.tree_hash(behavior.read_lock(behavior.lock_path()))}.tar"


class BootError(RuntimeError):
    """Машина не может стартовать: нет поведения, неверная настройка. Текст — без секретов."""


@dataclass
class Layout:
    run: Path = Path("/run/vetka")

    @property
    def state(self) -> Path:  # всё, что попадает в снимок
        return self.run / "state"

    @property
    def data(self) -> Path:  # LOG_DATA_DIR бота
        return self.state / "data"

    @property
    def caddy_data(self) -> Path:  # сертификаты Caddy — в снимке, чтобы не упираться в лимиты Let's Encrypt
        return self.state / "caddy"

    @property
    def behavior(self) -> Path:
        return self.run / "behavior"


@dataclass
class Commands:
    bot: list[str] = field(default_factory=lambda: [sys.executable, "-m", "logbot.main"])
    caddy: list[str] = field(default_factory=lambda: ["caddy", "run", "--config", str(CADDYFILE),
                                                      "--adapter", "caddyfile"])
    cloudflared: list[str] = field(default_factory=lambda: ["cloudflared", "tunnel", "--no-autoupdate", "run"])


def bot_env(base: dict[str, str], values: dict[str, str], layout: Layout) -> dict[str, str]:
    """Окружение бота: всё несекретное из контейнера, секреты — только из Secret Manager (`values`)."""
    env = {k: v for k, v in base.items() if k not in DROP_ENV}
    for name, var in tee.SECRETS.items():
        if var != "TUNNEL_TOKEN" and values.get(name):
            env[var] = values[name]
    env["LOG_DATA_DIR"] = str(layout.data)
    env["VETKA_BEHAVIOR_DIR"] = str(layout.behavior)
    env.setdefault("HOST", "127.0.0.1")
    return env


def _small_env(base: dict[str, str], **extra: str) -> dict[str, str]:
    env = {k: base[k] for k in ("PATH", "HOME", "LANG", "TZ") if k in base}
    env.update(extra)
    return env


class Boot:
    def __init__(self, store, layout: Layout = Layout(), commands: Commands = Commands(),
                 env: dict[str, str] | None = None, snapshot_minutes: float | None = None, renew_s: float = 60,
                 stop_grace: float = 25, lease_wait: float = 240, clock=time.monotonic):
        self.store = store
        self.layout = layout
        self.cmd = commands
        self.env = dict(os.environ if env is None else env)
        minutes = snapshot_minutes if snapshot_minutes is not None else float(
            self.env.get("VETKA_SNAPSHOT_MINUTES") or 5)
        self.snapshot_every = max(0.01, minutes) * 60
        self.renew_s = renew_s
        self.stop_grace = stop_grace
        self.lease_wait = lease_wait
        self.clock = clock
        self.lease = snapshot.Lease(store)
        self.snaps = snapshot.Snapshots(store)
        self.stop = asyncio.Event()

    # --- подготовка ---------------------------------------------------------------------------------------------
    async def load_behavior(self) -> None:
        name = behavior_object()
        got = await self.store.get(name)
        if got is None:
            raise BootError(f"нет {name} в бакете")
        snapshot.wipe(self.layout.behavior)
        await asyncio.to_thread(snapshot.unpack, got[0], self.layout.behavior)
        os.environ["VETKA_BEHAVIOR_DIR"] = str(self.layout.behavior)
        behavior.verify()  # не совпал с behavior.lock — BehaviorError, бот не стартует

    async def load_secrets(self) -> dict[str, str]:
        values = {}
        for name in tee.SECRETS:
            try:
                v = await self.store.secret(name)
            except tee.TeeError as e:
                # LOG-62: доступ к токену второго бота образу ещё не выдан (allow-digest.sh) — работает один первый;
                # «Здоровье» тогда показывает одного бота. У остальных секретов отказ по-прежнему останавливает старт
                if name not in OPTIONAL_SECRETS or e.status != 403:
                    raise
                log.warning("secret %s: no access, skipped", name)
                continue
            if v:
                values[name] = v
        missing = [n for n in ("telegram-bot-token",) if n not in values]
        if missing:
            raise BootError("нет секрета: " + ", ".join(missing))
        log.info("secrets: %d of %d set", len(values), len(tee.SECRETS))
        return values

    # --- процессы -----------------------------------------------------------------------------------------------
    async def _spawn(self, name: str, argv: list[str], env: dict[str, str]):
        p = await asyncio.create_subprocess_exec(*argv, env=env, stdin=asyncio.subprocess.DEVNULL)
        log.info("%s: started", name)
        return p

    async def _terminate(self, name: str, p) -> int | None:
        if p is None or p.returncode is not None:
            return None if p is None else p.returncode
        p.send_signal(signal.SIGTERM)
        try:
            await asyncio.wait_for(p.wait(), self.stop_grace)
        except asyncio.TimeoutError:
            log.error("%s: no exit after SIGTERM, kill", name)
            p.kill()
            await p.wait()
        log.info("%s: exited %s", name, p.returncode)
        return p.returncode

    async def _snapshot(self) -> bool:
        try:
            await self.snaps.save(self.layout.state)
            return True
        except Exception as e:  # снимок не должен ронять работающего бота; ошибка — в журнал без данных
            log.error("snapshot failed: %s", type(e).__name__)
            return False

    # --- главный цикл -------------------------------------------------------------------------------------------
    async def run(self) -> int:
        host = (self.env.get("PUBLIC_HOST") or "").strip().lower()
        if not _HOST.match(host):
            raise BootError("PUBLIC_HOST должен быть именем без порта")
        old = (self.env.get("PUBLIC_HOST_OLD") or "").strip().lower()  # LOG-61: прежнее имя, Caddy уводит его на новое
        if old and not _HOST.match(old):
            raise BootError("PUBLIC_HOST_OLD должен быть именем без порта")
        if old == host:  # одно имя дважды Caddy не примет
            old = ""
        await self.lease.acquire(self.lease_wait)
        log.info("lease: acquired")
        await self.load_behavior()
        log.info("behavior: verified")
        snapshot.wipe(self.layout.state)
        mode = await self.snaps.restore(self.layout.state)
        self.layout.data.mkdir(parents=True, exist_ok=True)
        self.layout.caddy_data.mkdir(parents=True, exist_ok=True)
        log.info("state: %s", mode)
        if self.env.get("VETKA_CARD_ROLLBACK") == "1":
            return await self._run_card_rollback()
        values = await self.load_secrets()

        caddy = await self._spawn("caddy", self.cmd.caddy, _small_env(
            self.env, PUBLIC_HOST=host, PUBLIC_HOST_OLD=old, XDG_DATA_HOME=str(self.layout.caddy_data),
            XDG_CONFIG_HOME=str(self.layout.run / "caddy-config")))
        tunnel = None
        if values.get("tunnel-token"):
            tunnel = await self._spawn("cloudflared", self.cmd.cloudflared,
                                       _small_env(self.env, TUNNEL_TOKEN=values["tunnel-token"]))
        bot = await self._spawn("bot", self.cmd.bot, bot_env(self.env, values, self.layout))
        return await self.supervise(bot, caddy, tunnel)

    async def _run_card_rollback(self) -> int:
        from . import card

        rep = await asyncio.to_thread(card.rollback_boxes, self.layout.data)
        log.info("card_rollback: %s", json.dumps(rep, ensure_ascii=False))
        if not rep.get("ok"):
            await self.lease.release()
            return 1
        saved = await self._snapshot()
        if not saved:
            await self.lease.release()
            return 1
        log.info("card_rollback: saved; waiting for stop")
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self.stop.set)
        try:
            while not self.stop.is_set():
                try:
                    await asyncio.wait_for(self.stop.wait(), timeout=self.renew_s)
                except asyncio.TimeoutError:
                    try:
                        await self.lease.renew()
                    except snapshot.LeaseLost:
                        log.error("lease: lost during card_rollback wait")
                        return 1
                    except tee.TeeError as e:
                        log.error("lease: renew failed: %s", type(e).__name__)
        finally:
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.remove_signal_handler(sig)
        await self.lease.release()
        return 0

    async def supervise(self, bot, caddy, tunnel) -> int:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self.stop.set)
        waits = {"bot": asyncio.ensure_future(bot.wait()), "caddy": asyncio.ensure_future(caddy.wait())}
        tunnel_wait = asyncio.ensure_future(tunnel.wait()) if tunnel is not None else None
        stop_wait = asyncio.ensure_future(self.stop.wait())
        last_snap = last_renew = self.clock()
        reason = ""
        try:
            while True:
                pending = [stop_wait, *waits.values()] + ([tunnel_wait] if tunnel_wait is not None else [])
                tick = min(self.renew_s, self.snapshot_every)
                done, _ = await asyncio.wait(pending, timeout=tick, return_when=asyncio.FIRST_COMPLETED)
                if stop_wait in done:
                    reason = "stop"
                    break
                ended = [n for n, w in waits.items() if w in done]
                if ended:
                    reason = ended[0]
                    break
                if tunnel_wait is not None and tunnel_wait in done:
                    log.error("cloudflared: exited %s, admin unavailable", tunnel.returncode)
                    tunnel_wait = None
                now = self.clock()
                if now - last_renew >= self.renew_s:
                    try:
                        await self.lease.renew()
                    except snapshot.LeaseLost:
                        log.error("lease: lost, stopping without snapshot")
                        await self._terminate("bot", bot)
                        await self._terminate("caddy", caddy)
                        await self._terminate("cloudflared", tunnel)
                        return 1
                    except tee.TeeError as e:
                        log.error("lease: renew failed: %s", type(e).__name__)
                    last_renew = now
                if now - last_snap >= self.snapshot_every:
                    await self._snapshot()
                    last_snap = self.clock()
        finally:
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.remove_signal_handler(sig)
            stop_wait.cancel()

        log.info("shutdown: %s", reason)
        code = await self._terminate("bot", bot)
        saved = await self._snapshot()
        await self._terminate("caddy", caddy)
        await self._terminate("cloudflared", tunnel)
        await self.lease.release()
        if reason == "stop":
            return 0 if saved else 1
        return code if reason == "bot" and code else 1


async def _main() -> int:
    keys = tee.KeyProject.from_env()
    async with aiohttp.ClientSession() as session:
        return await Boot(tee.Google(session, keys)).run()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if os.environ.get("VETKA_CONFIDENTIAL") != "1":
        raise SystemExit("logbot.boot запускается только в образе защищённой машины (VETKA_CONFIDENTIAL=1)")
    try:
        code = asyncio.run(_main())
    except (tee.TeeError, snapshot.SnapshotError, snapshot.LeaseBusy, BootError, behavior.BehaviorError) as e:
        log.error("boot failed: %s: %s", type(e).__name__, e)
        time.sleep(30)  # launcher перезапустит контейнер (tee-restart-policy=Always); без паузы — частый цикл
        code = 1
    sys.exit(code)


if __name__ == "__main__":
    main()
