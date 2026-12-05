import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pymax import Message

from maxgate.max.client import MaxClient
from maxgate.max.media import is_oneme, oneme_ssl_context
from maxgate.max.providers import PasswordProvider, SavedSessionOnly, SmsCodeProvider


async def test_queue_providers():
    sms, password = SmsCodeProvider(), PasswordProvider()
    waiting = asyncio.create_task(sms.get_code("+1000"))
    await sms.requested.wait()
    await sms.queue.put("fake-code")
    assert await waiting == "fake-code"
    assert not sms.requested.is_set()
    await password.queue.put("fake-password")
    assert await password.get_password() == "fake-password"
    with pytest.raises(TimeoutError):
        await SmsCodeProvider(timeout=0.001).get_code("+1000")
    with pytest.raises(RuntimeError):
        await SavedSessionOnly().authenticate(None)


async def test_lifecycle_and_history():
    handlers = []
    stopped = asyncio.Event()

    async def start():
        try:
            await handlers[0](None)
            await asyncio.Future()
        finally:
            stopped.set()

    client = SimpleNamespace(
        on_start=lambda: handlers.append,
        start=start,
        fetch_history=AsyncMock(return_value=[Message(id=1, time=1, type="USER")]),
    )
    adapter = MaxClient(client)
    await adapter.wait_ready(1)
    assert (await adapter.fetch_history(42))[0].chat_id == 42
    await adapter.stop()
    assert stopped.is_set()
    assert not adapter.ready.is_set()


def test_tls_scope():
    import ssl

    assert is_oneme("https://fd2.oneme.ru/x")
    assert not is_oneme("https://oneme.ru.example.org/x")
    assert not is_oneme("https://fakeoneme.ru/x")
    context = oneme_ssl_context()
    assert context.check_hostname
    assert context.verify_mode == ssl.CERT_REQUIRED


async def test_download_redirect_uses_default_trust_for_external_host(monkeypatch, tmp_path):
    import ssl

    from maxgate.max.media import download

    class Response:
        content_length = 3

        def __init__(self, status, headers):
            self.status, self.headers = status, headers
            self.content = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        def raise_for_status(self):
            pass

        async def iter_chunked(self, _):
            yield b"abc"

    class Http:
        def __init__(self):
            self.calls = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        def get(self, url, **kwargs):
            self.calls.append((url, kwargs))
            if len(self.calls) == 1:
                return Response(302, {"Location": "https://example.org/media"})
            return Response(200, {})

    http = Http()
    monkeypatch.setattr("maxgate.max.media.aiohttp.ClientSession", lambda **_: http)
    dest = tmp_path / "media"
    await download("https://fd2.oneme.ru/file", dest)
    assert dest.read_bytes() == b"abc"
    assert isinstance(http.calls[0][1]["ssl"], ssl.SSLContext)
    assert http.calls[1][1]["ssl"] is True
    assert all(not call[1]["allow_redirects"] for call in http.calls)


async def test_reaction_adapter_uses_real_pymax_payload():
    from pymax.api.messages.service import MessageService
    from pymax.protocol import Opcode

    app = SimpleNamespace(
        invoke=AsyncMock(
            return_value=SimpleNamespace(payload={"reactionInfo": {"yourReaction": "👍"}})
        )
    )
    service = MessageService(app)
    client = SimpleNamespace(
        on_start=lambda: lambda fn: fn,
        add_reaction=service.add_reaction,
        remove_reaction=service.remove_reaction,
    )
    adapter = MaxClient(client)
    await adapter.add_reaction(10, 20, "👍")
    opcode, payload = app.invoke.call_args.args
    assert opcode == Opcode.MSG_REACTION
    assert payload["reaction"] == {"reactionType": "EMOJI", "id": "👍"}
    # ReactionInfoPayload deliberately has no enum; only MAX can accept/reject an emoji.
    await adapter.add_reaction(10, 20, "🧪")
    assert app.invoke.call_args.args[1]["reaction"]["id"] == "🧪"
    await adapter.remove_reaction(10, 20)
    assert app.invoke.call_args.args[0] == Opcode.MSG_CANCEL_REACTION


async def test_voice_api_refusal_does_not_retry_as_file(tmp_path):
    from pymax.exceptions import ApiError

    from maxgate.domain import Attachment, RelayMessage

    path = tmp_path / "voice.ogg"
    path.write_bytes(b"OggSfixture")
    client = SimpleNamespace(
        on_start=lambda: lambda fn: fn,
        send_message=AsyncMock(side_effect=ApiError(opcode=64, error="error.message.invalid")),
    )
    adapter = MaxClient(client)
    with pytest.raises(ApiError):
        await adapter.send(10, RelayMessage(attachments=[Attachment("voice", path)]))
    client.send_message.assert_awaited_once()


async def test_delete_for_all_participants():
    client = SimpleNamespace(
        on_start=lambda: lambda fn: fn, delete_message=AsyncMock(return_value=True)
    )
    adapter = MaxClient(client)
    assert await adapter.delete(10, 20)
    client.delete_message.assert_awaited_once_with(10, [20], for_me=False)


@pytest.mark.parametrize(
    "fields,expected",
    [
        ({"name": "Анна", "firstName": "Анна", "lastName": "Иванова"}, "Анна Иванова"),
        ({"name": "Анна", "lastName": "Иванова"}, "Анна Иванова"),
        ({"name": "Анна"}, "Анна"),
        ({"name": "Анна Иванова", "lastName": "Иванова"}, "Анна Иванова"),
        ({"name": "Анна", "firstName": " ", "lastName": " Иванова "}, "Анна Иванова"),
        ({"firstName": "Анна", "lastName": "Иванова"}, "Анна Иванова"),
    ],
)
async def test_user_name_includes_surname(fields, expected):
    from pymax import User

    client = SimpleNamespace(
        on_start=lambda: lambda fn: fn,
        get_user=AsyncMock(return_value=User(id=2, names=[fields])),
    )
    assert await MaxClient(client).user_name(2) == expected


async def test_pymax_250_dispatcher_on_start_and_default_arg_callback(tmp_path):
    from pymax.config import ExtraConfig
    from pymax.protocol import Command, InboundFrame, Opcode
    from pymax.versions.catalog import VersionCatalog

    from maxgate.max.client import GateClient
    from maxgate.max.providers import SavedSessionOnly

    client = GateClient(
        phone="+1000",
        work_dir=str(tmp_path),
        catalog=VersionCatalog(),
        auth_flow=SavedSessionOnly(),
        extra_config=ExtraConfig(persist_session=False, relogin=False, log_level="WARNING"),
    )
    adapter = MaxClient(client)
    started = asyncio.Event()
    received = []

    async def on_start(_):
        started.set()

    async def handle_message(msg):
        received.append(msg.text)

    async def callback(data, _, method=handle_message):
        await method(data)

    adapter.on("start", on_start)
    adapter.on("message", callback)
    reactions = []

    async def on_reaction(event, _):
        reactions.append((event.chat_id, event.message_id, event.total_count))

    adapter.on("reaction_update", on_reaction)

    client._config = await client._prepare_config()
    client._connection = SimpleNamespace(on_event=None, on_close=None, is_open=False)
    app = client._build_app()

    await app.dispatcher.emit_start(client)
    await asyncio.wait_for(asyncio.gather(adapter.ready.wait(), started.wait()), 1)
    await app.dispatcher.dispatch(
        InboundFrame(
            opcode=Opcode.NOTIF_MESSAGE,
            cmd=Command.REQUEST,
            seq=1,
            payload={
                "chatId": 10,
                "message": {"id": 1, "sender": 2, "time": 1000, "type": "USER", "text": "hi"},
            },
            raw={},
        )
    )
    await app.dispatcher.dispatch(
        InboundFrame(
            opcode=Opcode.NOTIF_MSG_REACTIONS_CHANGED,
            cmd=Command.REQUEST,
            seq=2,
            payload={
                "chatId": 10,
                "messageId": 1,
                "counters": [{"reaction": "🔥", "count": 1}],
                "totalCount": 1,
            },
            raw={},
        )
    )
    assert received == ["hi"]
    assert reactions == [(10, 1, 1)]
    await app.dispatcher.stop_startup_tasks()


def test_from_max_handles_pymax_250_inline_keyboard_and_post_id():
    from pymax.types import AttachmentType

    from maxgate.max.messages import from_max

    msg = Message.model_validate(
        {
            "id": 10,
            "chatId": -100,
            "postId": 5,
            "sender": 2,
            "time": 1000,
            "type": "USER",
            "text": "Service message",
            "attaches": [
                {
                    "_type": "INLINE_KEYBOARD",
                    "callbackId": "cb-1",
                    "keyboard": {
                        "buttons": [
                            [{"type": "LINK", "text": "Open", "url": "https://example.org"}]
                        ]
                    },
                }
            ],
        }
    )
    relay = from_max(msg)
    assert msg.post_id == 5
    assert relay.text == "Service message"
    assert [n.text for n in relay.notes] == [f"Вложение MAX: {AttachmentType.INLINE_KEYBOARD}"]
