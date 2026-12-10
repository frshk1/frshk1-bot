import base64
import json
import logging
import os
import re
import traceback
from datetime import datetime

import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or "0")
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()

BASE_WEBHOOK_URL = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
WEBHOOK_PATH = "/webhook"
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "frshk1_secret_token").strip()
PORT = int(os.getenv("PORT", "10000"))

REPO_OWNER = "frshk1ltb"
REPO_NAME = "frshk1ltb"
FILE_PATH = "data.json"
TARGET_NICK = "frshk1ltb"

if not BOT_TOKEN or not ADMIN_ID or not GITHUB_TOKEN:
    raise RuntimeError("Не заданы BOT_TOKEN, ADMIN_ID или GITHUB_TOKEN.")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


def is_admin(message: types.Message) -> bool:
    return message.from_user is not None and message.from_user.id == ADMIN_ID


def extract_date_from_text(text: str) -> str:
    match = re.search(r"\[\s*(\d{4}-\d{2}-\d{2})\s*\]", text)
    if match:
        return match.group(1)
    return datetime.now().strftime("%Y-%m-%d")


def extract_position(line: str) -> int | None:
    match = re.match(r"^\s*#?\s*(\d{1,4})\s*(?:/|\||\)|\.|-)", line.strip())
    if match:
        return int(match.group(1))
    return None


def to_youtube_embed(url: str) -> str | None:
    match = re.search(
        r"(?:youtube\.com/(?:watch\?v=|shorts/|embed/)|youtu\.be/)([A-Za-z0-9_-]{11})",
        url.strip(),
    )
    if not match:
        return None
    return f"https://www.youtube.com/embed/{match.group(1)}"


async def get_github_data(session: aiohttp.ClientSession) -> tuple[dict, str | None]:
    url = f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}/contents/{FILE_PATH}"
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
    }
    async with session.get(url, headers=headers) as resp:
        if resp.status == 404:
            return {"results": [], "best_moments": []}, None
        resp.raise_for_status()
        payload = await resp.json()
        raw_text = base64.b64decode(payload["content"]).decode("utf-8")
        data = json.loads(raw_text) if raw_text.strip() else {}
        if not isinstance(data.get("results"), list):
            data["results"] = []
        if not isinstance(data.get("best_moments"), list):
            data["best_moments"] = []
        return data, payload.get("sha")


async def save_github_data(
    session: aiohttp.ClientSession,
    data: dict,
    sha: str | None,
    commit_message: str,
) -> None:
    url = f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}/contents/{FILE_PATH}"
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
    }
    encoded = base64.b64encode(
        json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    ).decode("utf-8")
    body = {"message": commit_message, "content": encoded}
    if sha:
        body["sha"] = sha

    async with session.put(url, headers=headers, json=body) as resp:
        resp.raise_for_status()


@dp.message(Command("start"), is_admin)
async def cmd_start(message: types.Message) -> None:
    await message.answer(
        "Бот активен (Webhook / Render):\n"
        "• Перешлите таблицу результатов — сохраню позицию для `frshk1`.\n"
        "• Отправьте ссылку на YouTube — обновлю *Best Moments*.",
        parse_mode="Markdown",
    )


@dp.message(F.text.regexp(r"(https?://)?(www\.)?(youtube\.com|youtu\.be)/\S+"), is_admin)
async def handle_youtube(message: types.Message) -> None:
    embed_url = to_youtube_embed(message.text or "")
    if not embed_url:
        await message.answer("Не удалось распознать ссылку на YouTube.")
        return

    async with aiohttp.ClientSession() as session:
        data, sha = await get_github_data(session)
        data["best_moments"] = [
            {"url": embed_url, "updated_at": datetime.now().strftime("%Y-%m-%d")}
        ]
        await save_github_data(session, data, sha, "Update best moments video")

    await message.answer(f"Видео Best Moments обновлено:\n{embed_url}")


@dp.message(F.text, is_admin)
async def handle_results(message: types.Message) -> None:
    text = message.text or ""
    target_line = next(
        (
            line.strip()
            for line in text.splitlines()
            if re.search(rf"\b{re.escape(TARGET_NICK)}\b", line, re.IGNORECASE)
        ),
        None,
    )
    if not target_line:
        await message.answer(f"Ник `{TARGET_NICK}` не найден в сообщении.", parse_mode="Markdown")
        return

    position = extract_position(target_line)
    if position is None:
        await message.answer(f"Нашёл строку `{target_line}`, но не понял позицию.", parse_mode="Markdown")
        return

    event_date = extract_date_from_text(text)

    async with aiohttp.ClientSession() as session:
        data, sha = await get_github_data(session)
        data["results"] = [r for r in data["results"] if r.get("date") != event_date]
        data["results"].insert(0, {"date": event_date, "position": position})
        await save_github_data(session, data, sha, f"Update position #{position} for {event_date}")

    await message.answer(f"Сохранено: позиция *#{position}* за *{event_date}*", parse_mode="Markdown")


async def on_startup(bot: Bot) -> None:
    if not BASE_WEBHOOK_URL:
        logging.warning("RENDER_EXTERNAL_URL не задан — вебхук не зарегистрирован автоматически.")
        return
    webhook_url = f"{BASE_WEBHOOK_URL}{WEBHOOK_PATH}"
    try:
        await bot.set_webhook(
            url=webhook_url,
            secret_token=WEBHOOK_SECRET,
            drop_pending_updates=False,
        )
        logging.info("Webhook установлен: %s", webhook_url)
    except Exception:
        logging.error("Ошибка при установке webhook:\n%s", traceback.format_exc())


async def healthcheck(_request: web.Request) -> web.Response:
    return web.Response(text="OK // frshk1 bot is running")


def main() -> None:
    try:
        dp.startup.register(on_startup)

        app = web.Application()
        app.router.add_get("/", healthcheck)

        webhook_handler = SimpleRequestHandler(
            dispatcher=dp,
            bot=bot,
            secret_token=WEBHOOK_SECRET,
        )
        webhook_handler.register(app, path=WEBHOOK_PATH)
        setup_application(app, dp, bot=bot)

        logging.info("Запуск сервера на порту %s", PORT)
        web.run_app(app, host="0.0.0.0", port=PORT)
    except Exception:
        logging.error("Критическая ошибка запуска bot.py:\n%s", traceback.format_exc())
        raise


if __name__ == "__main__":
    main()
