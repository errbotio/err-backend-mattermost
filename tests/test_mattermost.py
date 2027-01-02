import asyncio
import importlib.metadata
import io
import json
import logging
import pickle
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, create_autospec, patch

import pytest
from errbot.backend_plugin_manager import BackendPluginManager
from errbot.backends.base import (
    AWAY,
    ONLINE,
    STREAM_ERROR,
    STREAM_SUCCESSFULLY_TRANSFERED,
    Card,
    Message,
    Person,
    Room,
    RoomDoesNotExistError,
    RoomError,
    RoomOccupant,
    Stream,
    UserDoesNotExistError,
)
from errbot.bootstrap import CORE_BACKENDS, bot_config_defaults
from errbot.core import ErrBot
from errbot.storage.shelf import ShelfStoragePlugin
from errbot.utils import entry_point_plugins, find_roots
from mattermostautodriver import TypedDriver
from mattermostautodriver.exceptions import InvalidOrMissingParameters, NotEnoughPermissions, ResourceNotFound

from err_backend_mattermost import MattermostBackend
from err_backend_mattermost.mattermostlib.mattermostPerson import MattermostPerson, set_active_backend
from err_backend_mattermost.mattermostlib.mattermostRoom import MattermostRoom
from err_backend_mattermost.mattermostlib.mattermostRoomOccupant import MattermostRoomOccupant


def _make_config(tmp_path):
    config = SimpleNamespace(
        BOT_DATA_DIR=str(tmp_path),
        BOT_LOG_FILE=str(tmp_path / "errbot.log"),
        BOT_EXTRA_PLUGIN_DIR=None,
        BOT_LOG_LEVEL=logging.DEBUG,
        BOT_ASYNC=False,
        BOT_PREFIX="!",
        BOT_ADMINS=("@admin",),
        BOT_IDENTITY={
            "team": "test-team",
            "server": "mattermost.example.com/",
            "token": "secret-token",
            "scheme": "https",
            "port": 8065,
            "insecure": False,
            "timeout": 30,
        },
    )
    bot_config_defaults(config)
    return config


@pytest.fixture
def bot_config(tmp_path):
    return _make_config(tmp_path)


@pytest.fixture
def backend(bot_config):
    mm = MattermostBackend(bot_config)
    real_driver = TypedDriver(
        options={
            "scheme": "https",
            "url": "mattermost.example.com",
            "port": 8065,
            "token": "secret-token",
        }
    )
    mm.driver = create_autospec(real_driver, instance=True)
    mm.driver.options = {
        "scheme": "https",
        "url": "mattermost.example.com",
        "port": 8065,
    }
    mm.driver.client = create_autospec(real_driver.client, instance=True)
    mm.driver.client.url = "https://mattermost.example.com:8065/api/v4"
    mm.driver.client.token = "secret-token"
    mm.driver.users = create_autospec(real_driver.users, instance=True)
    mm.driver.teams = create_autospec(real_driver.teams, instance=True)
    mm.driver.channels = create_autospec(real_driver.channels, instance=True)
    mm.driver.files = create_autospec(real_driver.files, instance=True)
    mm.driver.posts = create_autospec(real_driver.posts, instance=True)
    real_driver.close()
    mm.teamid = "team-1"
    mm.bot_identifier = MattermostPerson(mm.driver, userid="bot-1", teamid="team-1")
    mm.plugin_manager = MagicMock()
    mm.plugin_manager.get_all_active_plugins.return_value = []
    return mm


class TestPackaging:
    def test_entry_point_registered(self):
        eps = importlib.metadata.entry_points(group="errbot.backend_plugins")
        names = [ep.name for ep in eps]
        assert "mattermost" in names

        ep = next(ep for ep in eps if ep.name == "mattermost")
        backend_cls = ep.load()
        assert backend_cls.__name__ == "MattermostBackend"
        assert issubclass(backend_cls, ErrBot)

    def test_entry_point_discovers_plug_file(self):
        paths = entry_point_plugins("errbot.backend_plugins")
        plug_files = [
            Path(p) / "err_backend_mattermost.plug" for p in paths if (Path(p) / "err_backend_mattermost.plug").exists()
        ]
        assert plug_files, "Expected err_backend_mattermost.plug to be discoverable via errbot.backend_plugins"

    def test_repo_root_discovers_plug_file(self):
        repo_root = Path(__file__).resolve().parent.parent
        roots = find_roots(str(repo_root))
        expected = str(repo_root / "src" / "err_backend_mattermost")
        assert expected in roots

    def test_backend_plugin_manager_discovers_without_extra_search_dirs(self, bot_config):
        bpm = BackendPluginManager(bot_config, "errbot.backends", "Mattermost", ErrBot, CORE_BACKENDS)
        assert bpm.plugin_info is not None
        assert bpm.plugin_info.name == "Mattermost"
        assert bpm.plugin_info.module == "err_backend_mattermost"

        loaded = bpm.load_plugin()
        assert isinstance(loaded, ErrBot)
        assert loaded.mode == "mattermost"


class TestMattermostBackend:
    def test_init_and_properties(self, backend):
        assert backend.mode == "mattermost"
        assert backend.userid == "bot-1"
        assert backend.url == "mattermost.example.com"
        assert backend.team == "test-team"
        assert backend.cards_hook is None
        assert hash(backend) == 0

    def test_username_to_userid(self, backend):
        backend.driver.users.get_user_by_username.return_value = {"id": "user-42"}
        assert backend.username_to_userid("@alice") == "user-42"
        backend.driver.users.get_user_by_username.assert_called_once_with(username="alice")

        backend.driver.users.get_user_by_username.return_value = None
        with pytest.raises(UserDoesNotExistError):
            backend.username_to_userid("ghost")

    def test_build_identifier_user_and_room(self, backend):
        backend.driver.users.get_user_by_username.return_value = {"id": "user-1"}
        backend.driver.channels.create_direct_channel.return_value = {"id": "dm-1"}
        person = backend.build_identifier("@alice")
        assert isinstance(person, MattermostPerson)
        assert person.userid == "user-1"
        assert person.channelid == "dm-1"

        direct_by_id = backend.build_identifier("user-1")
        assert isinstance(direct_by_id, MattermostPerson)
        assert direct_by_id.userid == "user-1"

        backend.driver.channels.get_channel_by_name.return_value = {"id": "chan-1", "name": "town-square"}
        backend.driver.channels.get_channel.return_value = {"id": "chan-1", "name": "town-square"}
        room = backend.build_identifier("~town-square")
        assert isinstance(room, MattermostRoom)
        assert room.id == "chan-1"
        assert room.name == "town-square"

    def test_get_direct_channel_error(self, backend):
        backend.driver.channels.create_direct_channel.side_effect = InvalidOrMissingParameters(
            "bad", "err-id", "req-id", False
        )
        with pytest.raises(RoomDoesNotExistError):
            backend.get_direct_channel("bot-1", "bad-user")

    def test_prepare_message_body_chunks_and_closes_code_blocks(self, backend):
        assert backend.prepare_message_body("hello world", 100) == ["hello world"]
        assert backend.prepare_message_body("```\nunclosed", 100) == ["```\nunclosed\n```\n"]

        body = "```\n" + ("a" * 20) + "\n" + ("b" * 20) + "\n```"
        parts = backend.prepare_message_body(body, 25)
        assert len(parts) >= 2
        for part in parts:
            assert len(part) <= 25
            assert part.count("```") % 2 == 0

    def test_default_message_size_limit(self, backend):
        assert backend.message_size_limit == 16383

    @pytest.mark.parametrize("line_count", [200, 400])
    def test_send_message_log_tail_multi_part(self, backend, line_count):
        log_lines = [
            f"2026-12-27 20:{(i // 60) % 60:02d}:{i % 60:02d},123 INFO errbot.backends.mattermost "
            f"[line {i:04d}] payload={{'msg': '```inline```'}} " + ("x" * (100 + (i % 60)))
            for i in range(line_count)
        ]
        msg = Message("```\n" + "\n".join(log_lines) + "\n```")
        msg.frm = backend.bot_identifier
        msg.to = MattermostPerson(backend.driver, userid="user-1", channelid="dm-1", teamid="team-1")
        backend.driver.users.get_user.return_value = {"username": "alice"}

        backend.send_message(msg)

        calls = backend.driver.posts.create_post.call_args_list
        assert len(calls) >= (3 if line_count == 200 else 6)

        reconstructed_lines = []
        for call in calls:
            part = call.kwargs["message"]
            assert len(part) <= 16383
            part_lines = part.splitlines()
            assert part_lines[0] == "```"
            assert part_lines[-1] == "```"
            assert len(part_lines) > 2
            reconstructed_lines.extend(part_lines[1:-1])

        assert reconstructed_lines == log_lines

    def test_prepare_message_body_code_block_after_prose_and_language_tag(self, backend):
        code_lines = [f"line_{i:02d} = {i}" for i in range(15)]
        body = "Summary header:\n```python\n" + "\n".join(code_lines) + "\n```\nFooter text"
        parts = backend.prepare_message_body(body, 60)

        assert len(parts) >= 3
        assert parts[0].startswith("Summary header:\n")
        assert parts[-1].endswith("Footer text")
        for part in parts:
            assert len(part) <= 60
        # Continuation chunks inside the code block reopen with the python tag
        assert any(part.startswith("```python\n") for part in parts[1:])
        # All code lines survive intact
        joined = "\n".join(parts)
        for line in code_lines:
            assert line in joined

    def test_prepare_message_body_edge_cases(self, backend):
        assert backend.prepare_message_body("", 100) == [""]
        with pytest.raises(ValueError):
            backend.prepare_message_body("hello", 0)

        # Inline triple backticks inside prose do not open a fenced block
        inline = "Use ```foo``` here and " + ("word " * 10)
        inline_parts = backend.prepare_message_body(inline, 30)
        assert all(len(p) <= 30 for p in inline_parts)
        assert "".join(inline_parts) == inline

        # Single oversized line inside a code block containing ``` splits safely
        long_code = "```\n" + "prefix ```mid``` " + ("z" * 40) + "\n```"
        long_parts = backend.prepare_message_body(long_code, 20)
        assert len(long_parts) >= 4
        for part in long_parts:
            assert len(part) <= 20
            lines = part.splitlines()
            assert lines[0] == "```"
            assert lines[-1] == "```"
            assert all(line.strip() != "```" for line in lines[1:-1])

        # Split landing right before closing fence does not emit an empty code block
        exact_body = "```\n" + ("a" * 11) + "\n```"
        exact_parts = backend.prepare_message_body(exact_body, 20)
        assert all(len(p) <= 20 for p in exact_parts)
        assert all(p.strip() != "```\n```" for p in exact_parts)

        # Tilde fences and 4-backtick fences containing 3-backtick lines
        four_bt = "````\nline1\n```\nline2\n````"
        four_parts = backend.prepare_message_body(four_bt, 20)
        assert all(len(p) <= 20 for p in four_parts)
        assert all(p.startswith("````\n") and p.rstrip("\n").endswith("````") for p in four_parts)

        tilde = "~~~\n" + "\n".join(f"item {i}" for i in range(10)) + "\n~~~"
        tilde_parts = backend.prepare_message_body(tilde, 25)
        assert len(tilde_parts) >= 2
        assert all(len(p) <= 25 for p in tilde_parts)
        assert all(p.startswith("~~~\n") and p.rstrip("\n").endswith("~~~") for p in tilde_parts)

        # Pathologically small limit falls back cleanly without raising or exceeding limit
        tiny_parts = backend.prepare_message_body("```\nabcdef\n```", 5)
        assert all(len(p) <= 5 for p in tiny_parts)
        assert "".join(tiny_parts) == "```\nabcdef\n```"

    def test_send_message_direct_and_threaded(self, backend):
        parent = Message("hi", extras={"root_id": "root-1"})
        msg = Message("hello **world**", parent=parent)
        msg.frm = backend.bot_identifier
        msg.to = MattermostPerson(backend.driver, userid="user-1", channelid="dm-1", teamid="team-1")
        backend.driver.users.get_user.return_value = {"username": "alice"}

        backend.send_message(msg)

        backend.driver.posts.create_post.assert_called_once()
        kwargs = backend.driver.posts.create_post.call_args.kwargs
        assert kwargs["channel_id"] == "dm-1"
        assert kwargs["root_id"] == "root-1"
        assert "hello" in kwargs["message"]

    def test_send_message_divert_to_private_from_room_occupant(self, backend):
        backend.driver.channels.get_channel.return_value = {"id": "chan-1", "name": "general"}
        backend.driver.users.get_user.return_value = {"username": "alice"}
        backend.driver.users.get_user_by_username.return_value = {"id": "user-1"}
        backend.driver.channels.create_direct_channel.return_value = {"id": "dm-9"}

        occupant = MattermostRoomOccupant(
            backend.driver, teamid="team-1", userid="user-1", channelid="chan-1", bot=backend
        )
        msg = Message("secret")
        msg.frm = backend.bot_identifier
        msg.to = occupant

        backend.send_message(msg)
        kwargs = backend.driver.posts.create_post.call_args.kwargs
        assert kwargs["channel_id"] == "dm-9"

    def test_send_card(self, backend):
        backend.driver.channels.get_channel.return_value = {"id": "chan-1", "name": "general"}
        room = MattermostRoom(channelid="chan-1", teamid="team-1", bot=backend)
        card = Card(
            body="Card body",
            to=room,
            summary="Summary",
            title="Title",
            link="https://example.com",
            image="https://example.com/img.png",
            thumbnail="https://example.com/thumb.png",
            color="green",
            fields=(("Key", "Val"),),
        )

        backend.send_card(card)

        backend.driver.client.call_webhook.assert_not_called()
        backend.driver.posts.create_post.assert_called_once()
        kwargs = backend.driver.posts.create_post.call_args.kwargs
        assert kwargs["channel_id"] == "chan-1"
        assert kwargs["message"] == ""
        assert kwargs["root_id"] is None
        attachment = kwargs["props"]["attachments"][0]
        assert attachment["pretext"] == "Summary"
        assert attachment["title"] == "Title"
        assert attachment["title_link"] == "https://example.com"
        assert attachment["image_url"] == "https://example.com/img.png"
        assert attachment["thumb_url"] == "https://example.com/thumb.png"
        assert attachment["text"] == "Card body"
        assert attachment["fallback"] == "Summary"
        assert attachment["color"] == "#008000"
        assert attachment["fields"] == [{"title": "Key", "value": "Val", "short": True}]

    def test_send_card_direct_message_and_threaded(self, backend):
        backend.driver.users.get_user.return_value = {"username": "alice"}
        parent = Message("hi", extras={"root_id": "root-42"})
        user = MattermostPerson(backend.driver, userid="user-1", channelid="dm-1", teamid="team-1")
        card = Card(
            body="DM card body",
            to=user,
            parent=parent,
            title="DM Title",
        )

        backend.send_card(card)

        backend.driver.posts.create_post.assert_called_once()
        kwargs = backend.driver.posts.create_post.call_args.kwargs
        assert kwargs["channel_id"] == "dm-1"
        assert kwargs["root_id"] == "root-42"
        attachment = kwargs["props"]["attachments"][0]
        assert attachment["title"] == "DM Title"
        assert attachment["text"] == "DM card body"
        assert attachment["fallback"] == "DM Title"

    def test_send_card_to_room_occupant_posts_to_room(self, backend):
        backend.driver.channels.get_channel.return_value = {"id": "chan-1", "name": "general"}
        occupant = MattermostRoomOccupant(
            backend.driver, teamid="team-1", userid="user-1", channelid="chan-1", bot=backend
        )
        card = Card(body="Room reply card", to=occupant)

        backend.send_card(card)

        backend.driver.posts.create_post.assert_called_once()
        kwargs = backend.driver.posts.create_post.call_args.kwargs
        assert kwargs["channel_id"] == "chan-1"
        assert kwargs["props"]["attachments"][0]["fallback"] == "Room reply card"

    def test_cards_hook_config_logs_deprecation_warning(self, tmp_path, caplog):
        config = _make_config(tmp_path)
        config.BOT_IDENTITY["cards_hook"] = "hook-legacy"
        with caplog.at_level(logging.WARNING, logger="errbot.backends.mattermost"):
            mm = MattermostBackend(config)
        assert mm.cards_hook == "hook-legacy"
        assert any("cards_hook" in rec.message and "deprecated" in rec.message for rec in caplog.records)

    def test_send_stream_request_to_room(self, backend):
        backend.driver.channels.get_channel.return_value = {"id": "chan-1", "name": "general"}
        backend.driver.files.upload_file.return_value = {"file_infos": [{"id": "file-1", "size": 11}]}
        room = MattermostRoom(channelid="chan-1", teamid="team-1", bot=backend)

        stream = backend.send_stream_request(
            room,
            io.BytesIO(b"hello world"),
            name="hello.txt",
            size=11,
            stream_type="text/plain",
        )

        assert isinstance(stream, Stream)
        assert stream.status == STREAM_SUCCESSFULLY_TRANSFERED
        assert stream.transfered == 11
        backend.driver.files.upload_file.assert_called_once()
        upload_kwargs = backend.driver.files.upload_file.call_args.kwargs
        assert upload_kwargs["channel_id"] == "chan-1"
        assert upload_kwargs["files"][0] == "hello.txt"
        assert upload_kwargs["files"][1] is stream
        assert upload_kwargs["files"][2] == "text/plain"
        backend.driver.posts.create_post.assert_called_once_with(
            channel_id="chan-1",
            message="",
            file_ids=["file-1"],
        )

    def test_send_stream_request_to_person_and_occupant(self, backend, tmp_path):
        backend.driver.channels.create_direct_channel.return_value = {"id": "dm-7"}
        backend.driver.files.upload_file.return_value = {"file_infos": [{"id": "file-2", "size": 4}]}
        person = MattermostPerson(backend.driver, userid="user-2", teamid="team-1")

        sample = tmp_path / "data.bin"
        sample.write_bytes(b"1234")
        with sample.open("rb") as fh:
            stream = backend.send_stream_request(person, fh)

        assert stream.status == STREAM_SUCCESSFULLY_TRANSFERED
        upload_kwargs = backend.driver.files.upload_file.call_args.kwargs
        assert upload_kwargs["channel_id"] == "dm-7"
        assert upload_kwargs["files"][0] == "data.bin"
        backend.driver.posts.create_post.assert_called_with(
            channel_id="dm-7",
            message="",
            file_ids=["file-2"],
        )

        # RoomOccupant uploads to its channel
        backend.driver.channels.get_channel.return_value = {"id": "chan-9", "name": "dev"}
        backend.driver.files.upload_file.reset_mock()
        backend.driver.posts.create_post.reset_mock()
        backend.driver.files.upload_file.return_value = {"file_infos": [{"id": "file-3", "size": 3}]}
        occupant = MattermostRoomOccupant(
            backend.driver, teamid="team-1", userid="user-2", channelid="chan-9", bot=backend
        )
        stream2 = backend.send_stream_request(occupant, io.BytesIO(b"abc"))
        assert stream2.status == STREAM_SUCCESSFULLY_TRANSFERED
        assert backend.driver.files.upload_file.call_args.kwargs["channel_id"] == "chan-9"
        assert backend.driver.files.upload_file.call_args.kwargs["files"][0] == "file"

    def test_send_stream_request_uses_thread_pool_when_async(self, backend):
        backend.driver.channels.get_channel.return_value = {"id": "chan-1", "name": "general"}
        backend.driver.files.upload_file.return_value = {"file_infos": [{"id": "file-9", "size": 2}]}
        backend.thread_pool = MagicMock()
        backend.thread_pool.apply_async.side_effect = lambda fn, args: fn(*args)
        room = MattermostRoom(channelid="chan-1", teamid="team-1", bot=backend)

        stream = backend.send_stream_request(room, io.BytesIO(b"ok"), name="ok.txt")

        backend.thread_pool.apply_async.assert_called_once()
        assert stream.status == STREAM_SUCCESSFULLY_TRANSFERED

    def test_send_stream_request_error_handling(self, backend):
        backend.driver.channels.get_channel.return_value = {"id": "chan-1", "name": "general"}
        room = MattermostRoom(channelid="chan-1", teamid="team-1", bot=backend)

        # Missing file_infos marks stream as errored without creating a post
        backend.driver.files.upload_file.return_value = {}
        stream = backend.send_stream_request(room, io.BytesIO(b"x"), name="bad.txt")
        assert stream.status == STREAM_ERROR
        backend.driver.posts.create_post.assert_not_called()

        # Exception during upload marks stream as errored
        backend.driver.files.upload_file.side_effect = InvalidOrMissingParameters("bad", "err", "req", False)
        stream2 = backend.send_stream_request(room, io.BytesIO(b"x"), name="bad2.txt")
        assert stream2.status == STREAM_ERROR

    def test_send_stream_request_with_in_reply_to(self, backend):
        backend.driver.channels.get_channel.return_value = {"id": "chan-1", "name": "general"}
        backend.driver.files.upload_file.return_value = {"file_infos": [{"id": "file-10", "size": 6}]}
        room = MattermostRoom(channelid="chan-1", teamid="team-1", bot=backend)

        parent = Message("please upload", extras={"id": "post-2", "root_id": "post-1"})
        stream = backend.send_stream_request(
            room,
            io.BytesIO(b"report"),
            name="report.txt",
            stream_type="text/plain",
            in_reply_to=parent,
        )

        assert stream.status == STREAM_SUCCESSFULLY_TRANSFERED
        backend.driver.posts.create_post.assert_called_once_with(
            channel_id="chan-1",
            message="",
            file_ids=["file-10"],
            root_id="post-1",
        )

    def test_send_stream_request_with_in_reply_to_without_root_id(self, backend):
        backend.driver.channels.get_channel.return_value = {"id": "chan-1", "name": "general"}
        backend.driver.files.upload_file.return_value = {"file_infos": [{"id": "file-11", "size": 5}]}
        room = MattermostRoom(channelid="chan-1", teamid="team-1", bot=backend)

        parent = Message("plain message")
        stream = backend.send_stream_request(
            room,
            io.BytesIO(b"plain"),
            name="plain.txt",
            in_reply_to=parent,
        )

        assert stream.status == STREAM_SUCCESSFULLY_TRANSFERED
        backend.driver.posts.create_post.assert_called_once_with(
            channel_id="chan-1",
            message="",
            file_ids=["file-11"],
        )

    def test_event_handlers(self, backend):
        backend.callback_message = MagicMock()
        backend.callback_mention = MagicMock()
        backend.callback_presence = MagicMock()
        backend.connect_callback = MagicMock()
        backend.callback_room_joined = MagicMock()
        backend.callback_room_left = MagicMock()

        backend.driver.channels.create_direct_channel.return_value = {"id": "dm-2"}

        post_payload = json.dumps(
            {
                "event": "posted",
                "data": {
                    "team_id": "team-1",
                    "channel_id": "dm-1",
                    "channel_type": "D",
                    "post": json.dumps({"id": "post-1", "user_id": "user-1", "message": "hello", "root_id": ""}),
                    "mentions": json.dumps(["user-2", "bot-1"]),
                },
                "broadcast": {"channel_id": "dm-1"},
            }
        )
        asyncio.run(backend.mattermost_event_handler(post_payload))
        backend.callback_message.assert_called_once()
        msg = backend.callback_message.call_args.args[0]
        assert msg.body == "hello"
        assert msg.extras["id"] == "post-1"
        assert msg.extras["root_id"] == "post-1"
        backend.callback_mention.assert_called_once()
        assert len(backend.callback_mention.call_args.args[1]) == 1

        status_payload = json.dumps({"event": "status_change", "data": {"user_id": "user-1", "status": "away"}})
        asyncio.run(backend.mattermost_event_handler(status_payload))
        presence = backend.callback_presence.call_args.args[0]
        assert presence.status == AWAY

        hello_payload = json.dumps({"event": "hello", "data": {}})
        asyncio.run(backend.mattermost_event_handler(hello_payload))
        backend.connect_callback.assert_called_once()
        assert backend.callback_presence.call_args.args[0].status == ONLINE

        custom_handler = MagicMock()
        backend.register_handler("custom_event", custom_handler)
        asyncio.run(backend.mattermost_event_handler(json.dumps({"event": "custom_event"})))
        custom_handler.assert_called_once()

    def test_build_reply_and_prefix(self, backend):
        backend.driver.channels.get_channel.return_value = {"id": "chan-1", "name": "general"}
        backend.driver.users.get_user.return_value = {"username": "alice"}
        occupant = MattermostRoomOccupant(
            backend.driver, teamid="team-1", userid="user-1", channelid="chan-1", bot=backend
        )
        incoming = Message("ping", frm=occupant, extras={"root_id": "root-99"})

        reply = backend.build_reply(incoming, text="pong", threaded=True)
        assert isinstance(reply.to, MattermostRoom)
        assert reply.extras["root_id"] == "root-99"
        assert reply.parent is incoming
        backend.driver.posts.get_post.assert_called_once_with(post_id="root-99")

        private_reply = backend.build_reply(incoming, text="dm", private=True)
        assert private_reply.to is occupant

        backend.prefix_groupchat_reply(reply, occupant)
        assert reply.body == "@alice: pong"
        assert backend.is_from_self(reply) is True
        assert backend.is_from_self(incoming) is False

    def test_rooms_and_channel_lookup_errors(self, backend):
        backend.driver.channels.get_channels_for_team_for_user.return_value = [
            {"id": "c1", "team_id": "team-1", "type": "O"},
            {"id": "c2", "team_id": "team-1", "type": "D"},
        ]
        backend.driver.channels.get_channel.return_value = {"id": "c1", "name": "general"}
        rooms = backend.rooms()
        assert len(rooms) == 1
        assert rooms[0].name == "general"

        backend.driver.channels.get_channel.return_value = {}
        with pytest.raises(RoomDoesNotExistError, match="c-missing"):
            backend.channelid_to_channelname("c-missing")

        backend.driver.channels.get_channel_by_name.return_value = {}
        with pytest.raises(RoomDoesNotExistError, match="missing-room"):
            backend.channelname_to_channelid("missing-room")

    def test_serve_once_ensures_event_loop(self, backend):
        fake_driver = MagicMock()
        fake_driver.teams.get_team_by_name.return_value = {"id": "team-1"}
        fake_driver.users.get_user.return_value = {"id": "bot-1"}
        fake_driver.client.token = "secret-token"
        fake_driver.init_websocket.side_effect = KeyboardInterrupt
        backend.disconnect_callback = MagicMock()

        with patch("err_backend_mattermost.err_backend_mattermost.TypedDriver", return_value=fake_driver) as mock_cls:
            assert backend.serve_once() is True

        opts = mock_cls.call_args.kwargs["options"]
        assert opts["keepalive"] is True
        fake_driver.login.assert_called_once()
        fake_driver.teams.get_team_by_name.assert_called_once_with(team_name="test-team")
        fake_driver.init_websocket.assert_called_once_with(event_handler=backend.mattermost_event_handler)
        backend.disconnect_callback.assert_called_once()

    @pytest.mark.parametrize("exc_cls", [ResourceNotFound, NotEnoughPermissions])
    def test_serve_once_team_access_error_gives_clear_message(self, backend, exc_cls):
        fake_driver = MagicMock()
        fake_driver.teams.get_team_by_name.side_effect = exc_cls("forbidden", "err-id", "req-id", False)

        with patch("err_backend_mattermost.err_backend_mattermost.TypedDriver", return_value=fake_driver):
            with pytest.raises(RuntimeError, match="Could not access Mattermost team 'test-team'"):
                backend.serve_once()

    @pytest.mark.parametrize("team_value", [None, "", "   "])
    def test_dm_only_mode_without_team(self, tmp_path, team_value):
        config = _make_config(tmp_path)
        if team_value is None:
            config.BOT_IDENTITY.pop("team")
        else:
            config.BOT_IDENTITY["team"] = team_value

        mm = MattermostBackend(config)
        assert mm.team == ""

        fake_driver = MagicMock()
        fake_driver.users.get_user.return_value = {"id": "bot-1"}
        fake_driver.client.token = "secret-token"
        fake_driver.init_websocket.side_effect = KeyboardInterrupt
        fake_driver.options = {"scheme": "https", "url": "mattermost.example.com", "port": 8065}
        mm.disconnect_callback = MagicMock()

        with patch("err_backend_mattermost.err_backend_mattermost.TypedDriver", return_value=fake_driver):
            assert mm.serve_once() is True

        fake_driver.teams.get_team_by_name.assert_not_called()
        assert mm.teamid == ""
        assert mm.rooms() == []
        assert mm.channels() == []
        assert mm.get_public_channels() == []
        with pytest.raises(RoomDoesNotExistError, match="no team configured"):
            mm.channelname_to_channelid("town-square")

        # Direct messages work and use team-agnostic /_redirect/pl/<postid> URLs;
        # channel events from teams are ignored.
        mm.callback_message = MagicMock()
        dm_event = {
            "event": "posted",
            "data": {
                "team_id": "",
                "channel_id": "dm-1",
                "channel_type": "D",
                "post": json.dumps({"id": "post-9", "user_id": "user-1", "message": "hi", "root_id": ""}),
            },
            "broadcast": {"channel_id": "dm-1"},
        }
        mm._message_event_handler(dm_event)
        mm.callback_message.assert_called_once()
        received = mm.callback_message.call_args.args[0]
        assert received.extras["url"] == "https://mattermost.example.com:8065/_redirect/pl/post-9"

        mm.callback_message.reset_mock()
        team_event = {
            "event": "posted",
            "data": {
                "team_id": "some-team-id",
                "channel_id": "chan-1",
                "channel_name": "town-square",
                "channel_type": "O",
                "post": json.dumps({"id": "post-10", "user_id": "user-1", "message": "hello", "root_id": ""}),
            },
            "broadcast": {"channel_id": "chan-1"},
        }
        mm._message_event_handler(team_event)
        mm.callback_message.assert_not_called()

    def test_shutdown_disconnects_and_closes_driver(self, backend):
        with patch.object(ErrBot, "shutdown"):
            backend.shutdown()
        backend.driver.disconnect.assert_called_once()
        backend.driver.logout.assert_called_once()
        backend.driver.close.assert_called_once()


class TestMattermostModels:
    def test_person_properties_and_caching(self, backend):
        backend.driver.users.get_user.return_value = {
            "username": "alice",
            "email": "alice@example.com",
            "first_name": "Alice",
            "last_name": "",
        }
        p1 = MattermostPerson(backend.driver, userid="u1", channelid="c1", teamid="t1")
        p2 = MattermostPerson(backend.driver, userid="u1", channelid="c2", teamid="t1")
        p3 = MattermostPerson(backend.driver, userid="u2", channelid="c1", teamid="t1")

        assert p1.username == "alice"
        assert p1.nick == "alice"
        assert p1.person == "@alice"
        assert p1.aclattr == "@alice"
        assert str(p1) == "@alice"
        assert p1.email == "alice@example.com"
        assert p1.fullname == "Alice"
        assert p1.client == "c1"
        assert p1.domain == "https://mattermost.example.com:8065/api/v4"
        assert p1 == p2
        assert p1 != p3
        assert p1 != "not-a-person"

    def test_room_operations(self, backend):
        with pytest.raises(ValueError):
            MattermostRoom(name="a", channelid="1", teamid="t1", bot=backend)
        with pytest.raises(ValueError):
            MattermostRoom(name="a", bot=backend)

        backend.driver.channels.get_channel_by_name.return_value = {
            "id": "chan-1",
            "name": "general",
            "type": "P",
            "header": "Topic text",
            "purpose": "Purpose text",
        }
        room = MattermostRoom(name="~general", teamid="team-1", bot=backend)
        assert room.name == "general"
        assert room.id == "chan-1"
        assert str(room) == "~general"
        assert room.private is True
        assert room.topic == "Topic text"
        assert room.purpose == "Purpose text"

        room.topic = "New topic"
        backend.driver.channels.update_channel.assert_called_with(channel_id="chan-1", id="chan-1", header="New topic")

        room.purpose = "New purpose"
        backend.driver.channels.update_channel.assert_called_with(
            channel_id="chan-1", id="chan-1", purpose="New purpose"
        )

        backend.driver.channels.get_channel.return_value = {"id": "chan-1", "name": "general"}
        backend.driver.channels.get_channel_stats.return_value = {"member_count": 205}
        backend.driver.channels.get_channel_members.side_effect = [
            [{"user_id": "u1"}],
            [{"user_id": "u2"}],
        ]
        occupants = room.occupants
        assert len(occupants) == 2
        assert backend.driver.channels.get_channel_members.call_args_list[0].kwargs == {
            "channel_id": "chan-1",
            "page": 0,
            "per_page": 200,
        }
        assert backend.driver.channels.get_channel_members.call_args_list[1].kwargs == {
            "channel_id": "chan-1",
            "page": 1,
            "per_page": 200,
        }

        backend.driver.channels.get_channels_for_team_for_user.return_value = [{"id": "chan-1", "name": "general"}]
        backend.driver.channels.get_public_channels_for_team.side_effect = [
            [{"id": "chan-2", "name": "random"}],
            [],
        ]
        assert room.exists is True
        assert room.joined is True

        room.create(private=True)
        backend.driver.channels.create_channel.assert_called_with(
            team_id="team-1", name="general", display_name="general", type="P"
        )

        backend.driver.channels.get_public_channels_for_team.side_effect = [[]]
        room.join()
        backend.driver.channels.add_channel_member.assert_called_with(channel_id="chan-1", user_id="bot-1")

        backend.driver.teams.get_team_stats.return_value = {"total_member_count": 205}
        backend.driver.users.get_users.side_effect = [
            [{"username": "bob", "id": "u-bob"}],
            [],
        ]
        room.invite("bob")
        assert backend.driver.users.get_users.call_args_list[0].kwargs == {
            "page": 0,
            "per_page": 200,
            "in_team": "team-1",
            "not_in_channel": "chan-1",
        }
        assert backend.driver.users.get_users.call_args_list[1].kwargs == {
            "page": 1,
            "per_page": 200,
            "in_team": "team-1",
            "not_in_channel": "chan-1",
        }
        backend.driver.channels.add_channel_member.assert_called_with(channel_id="chan-1", user_id="u-bob")

        backend.driver.channels.remove_user_from_channel.side_effect = NotEnoughPermissions(
            "denied", "err-id", "req-id", False
        )
        with pytest.raises(RoomError):
            room.leave()


class TestIdentifierCompliance:
    def _configure_lookup_mocks(self, backend):
        users_by_id = {
            "bot-1": {"id": "bot-1", "username": "errbot"},
            "user-1": {"id": "user-1", "username": "alice"},
            "user-2": {"id": "user-2", "username": "bob"},
        }
        users_by_name = {u["username"]: u for u in users_by_id.values()}
        channels_by_id = {
            "chan-1": {"id": "chan-1", "name": "town-square", "type": "O"},
            "chan-2": {"id": "chan-2", "name": "off-topic", "type": "P"},
        }
        channels_by_name = {c["name"]: c for c in channels_by_id.values()}

        backend.driver.users.get_user.side_effect = lambda user_id: users_by_id.get(user_id, {})
        backend.driver.users.get_user_by_username.side_effect = lambda username: users_by_name.get(username)
        backend.driver.channels.get_channel.side_effect = lambda channel_id: channels_by_id.get(channel_id, {})
        backend.driver.channels.get_channel_by_name.side_effect = lambda team_id, channel_name: channels_by_name.get(
            channel_name, {}
        )
        backend.driver.channels.create_direct_channel.side_effect = lambda options: {"id": "dm-1"}

    def test_build_identifier_round_trips(self, backend):
        self._configure_lookup_mocks(backend)

        person = MattermostPerson(backend.driver, userid="user-1", channelid="dm-1", teamid="team-1")
        built_person = backend.build_identifier(str(person))
        assert isinstance(built_person, MattermostPerson)
        assert not isinstance(built_person, RoomOccupant)
        assert built_person == person
        assert person == built_person
        assert str(built_person) == "@alice"

        bot_person = MattermostPerson(backend.driver, userid="bot-1", channelid="dm-1", teamid="team-1")
        backend.driver.channels.create_direct_channel.reset_mock()
        built_bot = backend.build_identifier(str(bot_person))
        assert isinstance(built_bot, MattermostPerson)
        assert built_bot == bot_person
        assert built_bot == backend.bot_identifier
        backend.driver.channels.create_direct_channel.assert_not_called()

        room = MattermostRoom(channelid="chan-1", teamid="team-1", bot=backend)
        built_room = backend.build_identifier(str(room))
        assert isinstance(built_room, MattermostRoom)
        assert isinstance(built_room, Room)
        assert built_room == room
        assert room == built_room
        assert str(built_room) == "~town-square"

        occupant = MattermostRoomOccupant(
            backend.driver, teamid="team-1", userid="user-1", channelid="chan-1", bot=backend
        )
        assert str(occupant) == "~town-square/alice"
        built_occupant = backend.build_identifier(str(occupant))
        assert isinstance(built_occupant, MattermostRoomOccupant)
        assert isinstance(built_occupant, RoomOccupant)
        assert isinstance(built_occupant, Person)
        assert built_occupant == occupant
        assert occupant == built_occupant
        assert built_occupant.room == room

        built_occupant_at = backend.build_identifier("~town-square/@alice")
        assert built_occupant_at == occupant

    @pytest.mark.parametrize("bad_id", ["", "   ", "~", "@", "~/", "~town-square/", "~/alice", "~town-square/@"])
    def test_build_identifier_rejects_invalid_strings(self, backend, bad_id):
        with pytest.raises(ValueError):
            backend.build_identifier(bad_id)

    def test_query_room_by_tilde_name_plain_name_and_channel_id(self, backend):
        self._configure_lookup_mocks(backend)

        room = MattermostRoom(channelid="chan-1", teamid="team-1", bot=backend)

        by_str = backend.query_room(str(room))
        assert isinstance(by_str, MattermostRoom)
        assert by_str == room
        assert room == by_str

        by_name = backend.query_room("town-square")
        assert by_name == room

        by_id = backend.query_room("chan-1")
        assert by_id == room
        assert by_id.name == "town-square"

        new_room = backend.query_room("brand-new-channel")
        assert isinstance(new_room, MattermostRoom)
        assert new_room.name == "brand-new-channel"
        assert new_room._id is None

    def test_resource_not_found_maps_to_errbot_errors(self, backend):
        backend.driver.users.get_user_by_username.side_effect = ResourceNotFound("missing", "err-id", "req-id", False)
        with pytest.raises(UserDoesNotExistError):
            backend.username_to_userid("nobody")

        backend.driver.channels.get_channel.side_effect = ResourceNotFound("missing", "err-id", "req-id", False)
        with pytest.raises(RoomDoesNotExistError):
            backend.channelid_to_channelname("bad-id")

        backend.driver.channels.get_channel_by_name.side_effect = ResourceNotFound("missing", "err-id", "req-id", False)
        with pytest.raises(RoomDoesNotExistError):
            backend.channelname_to_channelid("bad-name")

    def test_identifier_equality_symmetry(self, backend):
        self._configure_lookup_mocks(backend)

        person = MattermostPerson(backend.driver, userid="user-1", channelid="dm-1", teamid="team-1")
        room1 = MattermostRoom(channelid="chan-1", teamid="team-1", bot=backend)
        room2 = MattermostRoom(channelid="chan-2", teamid="team-1", bot=backend)
        occ_r1_u1 = MattermostRoomOccupant(
            backend.driver, teamid="team-1", userid="user-1", channelid="chan-1", bot=backend
        )
        occ_r2_u1 = MattermostRoomOccupant(
            backend.driver, teamid="team-1", userid="user-1", channelid="chan-2", bot=backend
        )
        occ_r1_u2 = MattermostRoomOccupant(
            backend.driver, teamid="team-1", userid="user-2", channelid="chan-1", bot=backend
        )

        assert person != occ_r1_u1
        assert occ_r1_u1 != person
        assert not (person == occ_r1_u1)
        assert not (occ_r1_u1 == person)
        assert person != room1
        assert room1 != person
        assert occ_r1_u1 != room1
        assert room1 != occ_r1_u1

        assert occ_r1_u1 != occ_r2_u1
        assert occ_r1_u1 != occ_r1_u2
        assert room1 != room2

        uncreated_a = MattermostRoom(name="future-room", teamid="team-1", bot=backend)
        uncreated_b = MattermostRoom(name="future-room", teamid="team-1", bot=backend)
        uncreated_c = MattermostRoom(name="other-room", teamid="team-1", bot=backend)
        assert uncreated_a == uncreated_b
        assert uncreated_a != uncreated_c
        assert hash(uncreated_a) == hash(uncreated_b)

        # All identifier types are hashable and consistent with equality
        assert hash(person) == hash(
            MattermostPerson(backend.driver, userid="user-1", channelid="dm-2", teamid="team-1")
        )
        assert hash(room1) == hash(MattermostRoom(name="town-square", teamid="team-1", bot=backend))
        assert hash(occ_r1_u1) == hash(
            MattermostRoomOccupant(backend.driver, teamid="team-1", userid="user-1", channelid="chan-1", bot=backend)
        )
        assert len({person, room1, occ_r1_u1}) == 3

    @pytest.mark.parametrize("protocol", [2, pickle.HIGHEST_PROTOCOL])
    def test_pickle_round_trip_all_identifiers(self, backend, protocol):
        self._configure_lookup_mocks(backend)

        person = MattermostPerson(backend.driver, userid="user-1", channelid="dm-1", teamid="team-1")
        assert str(person) == "@alice"
        room = MattermostRoom(channelid="chan-1", teamid="team-1", bot=backend)
        uncreated_room = MattermostRoom(name="future-room", teamid="team-1", bot=backend)
        occupant = MattermostRoomOccupant(
            backend.driver, teamid="team-1", userid="user-1", channelid="chan-1", bot=backend
        )
        assert str(occupant) == "~town-square/alice"

        for ident in (person, room, uncreated_room, occupant):
            unpickled = pickle.loads(pickle.dumps(ident, protocol=protocol))
            assert unpickled == ident
            assert ident == unpickled
            assert not (ident != unpickled)
            assert hash(unpickled) == hash(ident)
            assert str(unpickled) == str(ident)

        # Unpickling with an active backend re-attaches live driver/bot references
        uncached_person = MattermostPerson(backend.driver, userid="user-2", channelid="dm-2", teamid="team-1")
        restored_person = pickle.loads(pickle.dumps(uncached_person, protocol=protocol))
        assert restored_person == uncached_person
        assert restored_person._driver is backend.driver
        assert restored_person.username == "bob"

        restored_room = pickle.loads(pickle.dumps(room, protocol=protocol))
        assert restored_room._bot is backend
        assert restored_room.driver is backend.driver
        assert restored_room.private is False

        # Standalone unpickling (no active backend) degrades safely without crashing
        raw_person = pickle.dumps(uncached_person, protocol=protocol)
        raw_room = pickle.dumps(room, protocol=protocol)
        set_active_backend(None)
        try:
            detached_person = pickle.loads(raw_person)
            assert detached_person == uncached_person
            assert detached_person._driver is None
            assert detached_person.username == "bob"
            assert detached_person.email == ""
            assert detached_person.fullname == ""
            assert detached_person.domain == ""

            detached_room = pickle.loads(raw_room)
            assert detached_room._bot is None
            assert detached_room.driver is None
            assert detached_room.exists is False
            assert detached_room.joined is False
            assert detached_room.occupants == []
            with pytest.raises(RoomError):
                _ = detached_room.private
        finally:
            set_active_backend(backend)

    def test_shelf_storage_plugin_round_trip(self, backend, bot_config):
        self._configure_lookup_mocks(backend)

        person = MattermostPerson(backend.driver, userid="user-1", channelid="dm-1", teamid="team-1")
        bot_person = MattermostPerson(backend.driver, userid="bot-1", channelid="dm-1", teamid="team-1")
        room = MattermostRoom(channelid="chan-1", teamid="team-1", bot=backend)
        occupant = MattermostRoomOccupant(
            backend.driver, teamid="team-1", userid="user-1", channelid="chan-1", bot=backend
        )

        # Trigger str() before storing as Errbot plugins and BackendTester do
        assert str(person) == "@alice"
        assert str(bot_person) == "@errbot"
        assert str(room) == "~town-square"
        assert str(occupant) == "~town-square/alice"

        storage = ShelfStoragePlugin(bot_config).open("mattermost_compliance")
        try:
            for key, ident in [
                ("person", person),
                ("bot", bot_person),
                ("room", room),
                ("occupant", occupant),
            ]:
                storage.set(key, ident)
                loaded = storage.get(key)
                assert loaded == ident
                assert ident == loaded
                assert not (ident != loaded)
                assert str(loaded) == str(ident)
        finally:
            storage.close()
