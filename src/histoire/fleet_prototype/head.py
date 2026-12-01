# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Owner-only Telegram interface to the experimental local fleet socket."""

import argparse
import asyncio
import logging
import os
import re
import secrets
import time
import tomllib
from pathlib import Path
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from histoire.config import Config, read_token
from histoire.fleet_prototype.control import call

STATES = {
    "running": "Работает",
    "starting_or_unhealthy": "Запуск / нет свежего статуса",
    "stopped": "Остановлен",
    "error": "Ошибка процесса",
    "unmanaged": "Запущен вне головы",
}


def authorized(message: Message, sender_id: int, owner_id: int) -> bool:
    return (
        sender_id == owner_id
        and message.chat.id == owner_id
        and message.chat.type == "private"
        and message.business_connection_id is None
    )


def panel(result: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    lines = ["l’histoire · Аккаунты"]
    rows = []
    for instance in result["instances"]:
        size = instance["usage_bytes"]
        usage = "нет данных" if size is None else f"{size / 1024**2:.1f} МиБ"
        lines.append(
            f"\n{instance['label']} · {STATES.get(instance['state'], 'Недоступен')}\n"
            f"Архив: {usage} / {instance['budget_bytes'] / 1024**2:.0f} МиБ"
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{verb} · {instance['label']}", callback_data=f"{action}:{instance['id']}"
                )
                for action, verb in [("start", "▶"), ("stop", "■"), ("restart", "↻")]
            ]
        )
    rows.append([InlineKeyboardButton(text="Обновить", callback_data="status")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


class Head:
    def __init__(self, owner_id: int, socket: Path) -> None:
        if type(owner_id) is not int or owner_id <= 0:
            raise ValueError("invalid_head_owner")
        self.owner_id = owner_id
        self.socket = socket
        self.pending: dict[str, tuple[str, str, float]] = {}

    async def show(
        self, message: Message, action: str = "status", instance: str | None = None
    ) -> None:
        try:
            result = await call(self.socket, action, instance)
            text, keyboard = panel(result)
        except Exception:
            await message.answer("Управление недоступно. Проверь локальный supervisor.")
            return
        await message.answer(text, reply_markup=keyboard, parse_mode=None)

    async def message(self, message: Message) -> None:
        if message.from_user is None or not authorized(
            message, message.from_user.id, self.owner_id
        ):
            return
        if (message.text or "").split("@", 1)[0] in ("/start", "/accounts", "/status"):
            await self.show(message)
        else:
            await message.answer("Список аккаунтов: /accounts")

    async def callback(self, query: CallbackQuery) -> None:
        if not isinstance(query.message, Message) or not authorized(
            query.message, query.from_user.id, self.owner_id
        ):
            return
        data = query.data or ""
        await query.answer()
        if data == "status":
            await self.show(query.message)
            return
        now = time.monotonic()
        self.pending = {k: v for k, v in self.pending.items() if v[2] > now}
        if data.startswith("confirm:"):
            item = self.pending.pop(data[8:], None)
            if item is None:
                await query.message.answer("Подтверждение истекло или уже использовано.")
                return
            await self.show(query.message, item[0], item[1])
            return
        match = re.fullmatch(r"(start|stop|restart):([a-z][a-z0-9-]{0,23})", data)
        if match is None:
            return
        action, instance = match.groups()
        if action == "start":
            await self.show(query.message, action, instance)
            return
        if len(self.pending) >= 20:
            self.pending.clear()
        nonce = secrets.token_hex(8)
        self.pending[nonce] = (action, instance, now + 60)
        verb = "Остановить" if action == "stop" else "Перезапустить"
        await query.message.answer(
            f"{verb} {instance}? Во время остановки новые события не сохраняются. "
            "Подтверждение действует минуту.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(text="Подтвердить", callback_data="confirm:" + nonce),
                        InlineKeyboardButton(text="Назад", callback_data="status"),
                    ]
                ]
            ),
        )

    def dispatcher(self) -> Dispatcher:
        dispatcher = Dispatcher()
        dispatcher.message.register(self.message)
        dispatcher.callback_query.register(self.callback)
        return dispatcher


async def run(path: Path) -> None:
    data = tomllib.loads(path.read_text())
    if set(data) != {"owner_id", "token_file", "socket"}:
        raise ValueError("invalid_head_config")
    socket = (path.parent / data["socket"]).resolve()
    head = Head(data["owner_id"], socket)
    config = Config(
        token_file=(path.parent / data["token_file"]).resolve(),
        owner_id=head.owner_id,
        data_dir=socket.parent,
    )
    bot = Bot(read_token(config))
    try:
        if (await bot.get_webhook_info()).url:
            raise ValueError("head_webhook_must_be_removed_explicitly")
        await head.dispatcher().start_polling(
            bot,
            allowed_updates=["message", "callback_query"],
            handle_as_tasks=False,
        )
    finally:
        await bot.session.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(run(args.config))
    except KeyboardInterrupt:
        pass
    except Exception:
        parser.exit(1, "head: startup_failed; check token, configuration and network\n")


if __name__ == "__main__":
    main()
