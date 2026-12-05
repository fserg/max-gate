# PyMax 2.5.0: изменения относительно 2.4.1 и влияние на max-gate

Дата: 2026-12-05. Справочник дополняет базовый отчёт [pymax-2.4.1.md](./pymax-2.4.1.md).
Источники: PyPI JSON API (`maxapi-python==2.5.0`, загружен 2026-10-25), GitHub release `v2.5.0`,
пофайловое сравнение wheel `2.4.1` → `2.5.0`, живая проверка `uv run maxgate max-check 1`.

## 1. Метаданные

- Пакет: `maxapi-python==2.5.0` (`pymax.__version__ == "2.5.0"`), Python `>=3.10`.
- Базовые зависимости не изменились; добавлен необязательный extra `dishka` (`dishka>=1.10.1`)
  наряду с существующим `video` (`tinytag>=2.2.1`).
- Каталог версий (`VersionCatalog`): `RECOMMENDED_APP_VERSION` повышен с `26.25.0` до `26.37.1`
  (встроенный `apk_fingerprints.json` расширен с 45 до 61 версии; удалённый каталог
  `https://hashes.pymax.org/versions.json` на 2026-12-05 отдаёт 70 версий до `26.43.0`).
- Обновлён список профилей `ANDROID_DEVICES` в `pymax/config.py`.

## 2. Статус патчей и переопределений max-gate

| Компонент max-gate | Что изменилось в PyMax 2.5.0 | Нужен ли патч в max-gate |
|---|---|---|
| `maxgate/max/client.py` (`GateClient`) | В `BaseClient.start()` исправлен бесконечный цикл при `relogin=False` и отзыве токена (клиент закрывается и пробрасывает `ApiError`); при `relogin=True` повтор ограничен одной попыткой. В `start()`/`connect()` добавлен `except Exception: await self.close(); raise`. При reconnect `App` больше не пересоздаётся (`_reset_connection` вызывает `app.bind_connection` и не закрывает `store`), поэтому подмены на `app` сохраняются между переподключениями. | **Да.** `GateClient` по-прежнему нужен для перевода `FAIL_LOGIN_TOKEN`/`FAIL_LOGOUT_ALL` (независимо от opcode) в `SessionLost` для `AccountRunner`/`Supervisor`, а также для подмены `uploads`/`messages` и передачи `elements` в `send_message`/`edit_message`. |
| `maxgate/max/uploads.py` (`GateUploadService`) | `UploadService` получил `self.ssl_ctx` с `pymax/_data/rootca_ssl_rsa2022.crt` во всех методах загрузки, но применяет его безусловно ко всем URL, не запрещает HTTP и не отключает редиректы (`allow_redirects=True`). В `upload_photo()` исправлен разбор URL сервера (`photos` или `photoIds`, fallback на единственный ключ `result.photos`, параметр `upload_type: int = 0`). В `upload_voice()` ожидание `VOICE_READY` остаётся закомментированным. | **Да.** `GateUploadService` обязателен для политики TLS (HTTPS-only, ручная проверка каждого редиректа 307/308, расширенное доверие только `*.oneme.ru`). Исправление `upload_photo()` из 2.5.0 перенесено в `GateUploadService`. Fallback голосового файлом в `MaxClient.send()` остаётся актуальным (`docs/design.md §7.2`). |
| `maxgate/max/plaintext.py` (`GateMessageService`) | `Formatter.format_markdown()` сохраняет `_` внутри слов (`a_b_c`) и оставляет содержимое inline-кода/блоков кода буквальным, но по-прежнему парсит `*`, `_`, `~`, `[text](url)`, `#`, `>`. Опции отключить Markdown или передать `elements` в upstream `MessageService` нет. | **Да.** `GateMessageService` обязателен для plain-text и явных `elements` из Telegram (`docs/design.md §6.3`). Wire-контракт `SendMessagePayload`/`EditMessagePayload` и повтор при `attachment.not.ready` не изменились. |
| `maxgate/max/store.py` (`SessionStore`) | `StoreProtocol`, `SessionInfo` и `SyncState` (`pymax/session/`) не изменились. | Без изменений; миграции БД не требуются. |
| `maxgate/max/providers.py` | `SmsCodeProvider`, `PasswordProvider`, `AuthFlow` не изменились. | Без изменений. |
| `maxgate/max/media.py` | Файл `pymax/_data/rootca_ssl_rsa2022.crt` на месте и не изменился. | Без изменений. |
| `maxgate/relay/errors.py`, `maxgate/diagnostics.py` | `ApiError` и иерархия логгера `pymax` не изменились; `configure_logging()` по-прежнему не перетирает внешний `PyMaxHandler`. | Без изменений. |

## 3. Breaking changes и заметные изменения протокола/моделей

- **Фильтры и роутеры (`dispatch/`):**
  - Обычные функции и `lambda` больше не принимаются как фильтры — требуются подклассы `Filter`.
    `MaxClient.on()` фильтры не передаёт, поэтому не затронут.
  - В одном `Router` выполняется только первый подходящий обработчик конкретного `EventType`
    (затем обходятся дочерние роутеры). `on_start`, `on_error` и `on_disconnect` по-прежнему
    вызывают все зарегистрированные обработчики.
  - В `Dispatcher._call()` добавлено разрешение дополнительных обязательных параметров через DI;
    обработчики с дефолтными аргументами (`callback(data, _, method=method)`) связываются через
    `bind_partial` + `apply_defaults` и DI не затрагивают.
  - `on_raw` теперь вызывается в `finally` даже при ошибках разбора или обработки типизированного
    события.
  - Добавлен `InMemoryFSMStorage.isolate(client, event)`, сериализующий обработку `Message` по
    `(client_id, sender, chat_id)`.
- **TCP-протокол (`protocol/tcp/payload.py`):** снято ограничение `flags > 0x7F` при распаковке LZ4.
- **`InlineKeyboardAttachment`:** поле `keyboard` стало типизированной моделью `InlineKeyboard`
  (`buttons: list[list[Button]]`), добавлено обязательное поле `callback_id: str`. `UnknownAttachment`
  по-прежнему отклоняет известные `_type` (включая `INLINE_KEYBOARD`), поэтому схема клавиатуры
  валидируется строго. `maxgate/max/messages.py` содержимое `.keyboard` не читает.
- **Реакции и прочтение:** `read_message()` и `ReactionUpdateEvent.message_id` теперь используют
  `int` для обоих клиентов; `ReactionUpdateEvent` разворачивает `reactionInfo` (включая
  `your_reaction`); `NOTIF_MSG_YOU_REACTED` (opcode 156) добавлен в `EVENT_MAP` → `REACTION_UPDATE`.
  Живая проверка 2026-12-05 подтвердила: сервер MAX присылает `opcode=155`
  (`NOTIF_MSG_REACTIONS_CHANGED`, ключи `chatId`, `counters`, `messageId`, `totalCount`) при
  реакции собеседника, и PyMax 2.5.0 корректно доставляет его в `on_reaction_update`.
- **Новые возможности вне границ v1:** комментарии каналов (`Message.post_id`, `send_comment`,
  `fetch_comments` и др.), сторис (`StoriesService`, `on_story_update`), `send_callback()` для
  inline-кнопок, middleware, FSM и DI.

## 4. Живая проверка (2026-12-05)

- `uv run maxgate max-check 1` на локальной базе (`temp/data/maxgate.db`, `maxapi-python==2.5.0`):
  вход по сохранённой Session без SMS прошёл, `fetch_chats()` вернул 50 чатов без ошибок валидации.
- Живой стенд в Docker Compose: Relay текста и файлов в обе стороны прошёл; подтверждено
  получение `opcode=155` (`NOTIF_MSG_REACTIONS_CHANGED`) при реакции собеседника в MAX.
