# View-once capture (TOS gray zone)

Telegram treats view-once ("self-destructing") media as a client feature. A connected business
bot receives the message, but not the attachment; the file only exists while the owner has not
opened it yet. Saving it from a bot is therefore outside the documented Bot API surface and may
change without notice, so this is the one deliberately non-portable part of l’histoire.

## Mechanism

1. The incoming view-once message arrives stripped: `message_id`, `date`, maybe a caption,
   no `photo`/`video`.
2. The owner replies before opening. The reply update carries the original in
   `reply_to_message`, this time with real `file_id` values.
3. Normalization copies that media into `MessageEvent.capture` (`telegram._capture`).
4. Storage attaches it to the original message as a new revision with `media.urgent=1`
   (`storage._captured`), reusing the original caption. Nothing happens without
   `reply_to_message`, and repeated replies are deduplicated by existing media rows.
5. The media worker downloads urgent rows first and is woken immediately.
6. A `view_once` notification is queued and delivers the file as an attachment, even in
   `event_only` mode; text and caption follow in `full_text` mode.

Only media sent **to** the owner is captured: a copy the owner sends stays stripped, decided by
the original message's `from` id. Order matters: open the message first and Telegram deletes
it, so later replies carry no media.

## Invariants to keep

- `capture` stays `None` when there is no `reply_to_message` or no supported media. The reply
  must archive as an ordinary message.
- Dedupe is by media row state (`pending`, `downloading`, `ready`, `disabled`, `oversize`);
  `failed`/`unavailable` rows may be retried by a later reply.
- The target row is created only when it is missing and inside `capture_start`; an existing row
  is never rewritten outside its revision.
- `urgent` is set for captured rows only; ordinary pending order stays FIFO.
- Owner-sent originals are skipped before any row is written.
- The notification reuses the reply's update id but the original message id, and is
  deduplicated with the capture, so a repeated reply does not notify twice.
- Size and queue ceilings still apply: oversize view-once media is marked, not forced.

## Known limits

- Nothing captures media that was opened before it was replied to.
- A reply opened in the same second can arrive with `reply_to_message` already stripped.
- Bot downloads cap at 20 MB, so longer view-once videos end up `oversize`.
- Only `photo`, `video`, `voice`, `video_note` and `document` payloads are handled.

## Tests

`tests/test_telegram.py::test_view_once_original_is_captured_from_reply` and
`tests/test_storage.py::test_reply_capture_attaches_hidden_media_to_original_once` lock the
normalization and storage contract. `tests/test_storage.py` migration and `tests/test_backup.py`
cases cover the `urgent` column and schema 8.

## If it breaks

Keep the archive useful: preserve the stripped message and the reply, drop the capture, and
record the limit here. Do not replace the mechanism with forwarding or copying — view-once
media is not forwardable — and do not add a user session (MTProto) without a discussion.
