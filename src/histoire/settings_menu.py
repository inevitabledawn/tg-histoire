# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Account-local settings views and a closed callback vocabulary."""

from dataclasses import dataclass

from histoire.storage import Storage


@dataclass(frozen=True)
class SettingsMenu:
    text: str
    rows: tuple[tuple[tuple[str, str], ...], ...]


CHOICES = {
    "notifications": (
        ("off", "Выключены"),
        ("event_only", "Только событие"),
        ("full_text", "С текстом сообщения"),
    ),
    "media": (("off", "Не сохранять"), ("on", "Сохранять")),
    "own_deletions": (("off", "Не уведомлять"), ("on", "Уведомлять")),
}
TITLES = {
    "notifications": "Уведомления",
    "media": "Медиа",
    "own_deletions": "Свои сообщения",
    "retention": "Срок хранения",
}


def valid_value(section: str, value: str) -> bool:
    if section == "retention":
        return value == "forever" or (
            value.isascii() and value.isdecimal() and len(value) <= 4 and 1 <= int(value) <= 3650
        )
    return value in dict(CHOICES.get(section, ()))


def settings_menu(
    store: Storage, section: str = "home", confirm: str | None = None
) -> SettingsMenu:
    row = store.db.execute("SELECT * FROM settings").fetchone()
    values = {
        "notifications": row["notification_mode"],
        "media": "on" if row["media_enabled"] else "off",
        "own_deletions": "on" if row["notify_own_deletions"] else "off",
        "retention": str(row["retention_days"]) if row["retention_days"] else "forever",
    }
    prefix = f"settings:{store.owner_id}:"

    def button(label: str, action: str) -> tuple[str, str]:
        return label, prefix + action

    back = (button("‹ Назад к настройкам", "view:home"),)
    if confirm is not None:
        return SettingsMenu(
            f"⏳ Изменить срок хранения\n\nНовый срок: {confirm} дн.\n\n"
            "Сообщения и медиа старше этого срока будут удалены из архива. "
            "Вернуть их через бота не получится.",
            (
                (button("‹ Отмена", "view:retention"),),
                (button(f"Применить · {confirm} дн.", f"set:retention:{confirm}"),),
            ),
        )
    labels = {key: dict(CHOICES[key])[values[key]] for key in CHOICES}
    labels["retention"] = (
        "Бессрочно" if values["retention"] == "forever" else values["retention"] + " дн."
    )
    if section == "home":
        return SettingsMenu(
            "📜 l’histoire\nНастройки вашего аккаунта\n\n"
            f"Уведомления: {labels['notifications'].lower()}\n"
            f"Медиа: {labels['media'].lower()}\n"
            f"Удаления своих: {labels['own_deletions'].lower()}\n"
            f"Хранение: {labels['retention'].lower()}\n\n"
            "Выберите, что изменить.",
            (
                (button("🔔 Уведомления", "view:notifications"),),
                (button("🖼 Медиа", "view:media"),),
                (button("✉️ Свои сообщения", "view:own_deletions"),),
                (button("⏳ Хранение", "view:retention"),),
            ),
        )
    if section == "retention":
        days = row["retention_days"]

        def duration_button(n: int) -> tuple[str, str]:
            return button(("✓ " if days == n else "") + f"{n} дн.", f"confirm:retention:{n}")

        rows = [
            tuple(duration_button(n) for n in (1, 7, 30)),
            tuple(duration_button(n) for n in (90, 180, 365)),
            (button(("✓ " if days == 0 else "") + "Бессрочно", "set:retention:forever"),),
        ]
        if days:
            adjustments = tuple(
                button(label, f"confirm:retention:{days + delta}")
                for delta, label in (
                    (-30, "−30 дн."),
                    (-1, "−1 дн."),
                    (1, "+1 дн."),
                    (30, "+30 дн."),
                )
                if 1 <= days + delta <= 3650
            )
            rows.append(adjustments)
        rows.append(back)
        return SettingsMenu(
            f"⏳ Хранение\n\nСейчас: {labels['retention'].lower()}\n\n"
            "Выберите срок или оставьте архив бессрочным.\n"
            "Перед удалением старых записей бот попросит подтверждение.",
            tuple(rows),
        )
    choice_rows = tuple(
        (button(("✓ " if values[section] == value else "") + label, f"set:{section}:{value}"),)
        for value, label in CHOICES[section]
    )
    descriptions = {
        "notifications": (
            "🔔 Уведомления",
            "Только событие — без содержимого.\nС текстом — с сохранённым сообщением.",
        ),
        "media": (
            "🖼 Медиа",
            "Сохранять фото, видео, голосовые и файлы из доступных чатов.\n"
            "Изменение касается новых вложений; старые останутся в архиве.",
        ),
        "own_deletions": (
            "✉️ Свои сообщения",
            "Присылать уведомления, когда удалены сообщения, написанные вами?\n\n"
            "Для старых записей автор может быть неизвестен. "
            "Telegram не сообщает, кто нажал «Удалить».",
        ),
    }
    title, description = descriptions[section]
    return SettingsMenu(
        f"{title}\n\nСейчас: {labels[section].lower()}\n\n{description}",
        (*choice_rows, back),
    )
