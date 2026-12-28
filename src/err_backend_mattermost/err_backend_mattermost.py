import asyncio
import json
import logging
import os
import re
from functools import lru_cache
from typing import BinaryIO

from errbot.backends.base import (
    AWAY,
    ONLINE,
    Card,
    Identifier,
    Message,
    Presence,
    RoomDoesNotExistError,
    RoomOccupant,
    Stream,
    UserDoesNotExistError,
)
from errbot.core import ErrBot
from errbot.rendering import md
from errbot.utils import split_string_after
from mattermostautodriver import TypedDriver
from mattermostautodriver.exceptions import (
    ContentTooLarge,
    FeatureDisabled,
    InvalidOrMissingParameters,
    NoAccessTokenProvided,
    NotEnoughPermissions,
    ResourceNotFound,
)

try:
    from err_backend_mattermost.mattermostlib.mattermostPerson import (
        MattermostPerson,
        get_active_backend,
        set_active_backend,
    )
    from err_backend_mattermost.mattermostlib.mattermostRoom import MattermostRoom
    from err_backend_mattermost.mattermostlib.mattermostRoomOccupant import MattermostRoomOccupant
except ImportError:
    from mattermostlib.mattermostPerson import MattermostPerson, get_active_backend, set_active_backend
    from mattermostlib.mattermostRoom import MattermostRoom
    from mattermostlib.mattermostRoomOccupant import MattermostRoomOccupant

log = logging.getLogger("errbot.backends.mattermost")

# Default websocket timeout - this is needed to send a heartbeat
# to keep the connection alive
DEFAULT_TIMEOUT = 30

COLORS = {
    "white": "#FFFFFF",
    "cyan": "#00FFFF",
    "blue": "#0000FF",
    "red": "#FF0000",
    "green": "#008000",
    "yellow": "#FFA500",
}

_OPEN_FENCE_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$")


def _match_open_fence(line: str):
    """Match a CommonMark opening code fence line.

    Returns ``(fence_char, fence_len, reopen_line)`` or ``None``.
    """
    stripped = line.rstrip("\r\n")
    match = _OPEN_FENCE_RE.match(stripped)
    if not match:
        return None
    marker, info = match.group(1), match.group(2)
    fence_char = marker[0]
    # CommonMark: info strings for backtick code blocks cannot contain backticks
    # (avoids matching single-line inline code such as ```foo```).
    if fence_char == "`" and "`" in info:
        return None
    reopen_line = f"{marker}{info.rstrip()}\n"
    return fence_char, len(marker), reopen_line


def _is_closing_fence(line: str, fence_char: str, fence_len: int) -> bool:
    """Return True if *line* closes an open fence of *fence_char* with at least *fence_len* chars."""
    stripped = line.rstrip("\r\n")
    idx = 0
    while idx < len(stripped) and idx < 3 and stripped[idx] == " ":
        idx += 1
    count = 0
    while idx + count < len(stripped) and stripped[idx + count] == fence_char:
        count += 1
    if count < fence_len:
        return False
    return stripped[idx + count :].strip(" \t") == ""


def _closing_fence_suffix(text: str, fence_marker: str) -> str:
    """Return the closing fence suffix to append to *text*."""
    if text.endswith("\n"):
        return f"{fence_marker}\n"
    return f"\n{fence_marker}\n"


def _split_code_line(line: str, max_content: int, fence_char: str, fence_len: int) -> list[str]:
    """Split an oversized line inside a fenced code block into chunks <= *max_content*
    without creating a chunk that would be parsed as a closing fence.
    """
    chunks = []
    pos = 0
    length = len(line)
    while pos < length:
        end = min(pos + max_content, length)
        chunk = line[pos:end]
        if _is_closing_fence(chunk, fence_char, fence_len):
            lead = 0
            while lead < len(chunk) and lead < 3 and chunk[lead] == " ":
                lead += 1
            safe_len = max(1, min(max_content, lead + fence_len - 1))
            chunk = line[pos : pos + safe_len]
            pos += safe_len
        else:
            pos = end
        chunks.append(chunk)
    return chunks


class MattermostBackend(ErrBot):
    def __init__(self, config):
        super().__init__(config)
        identity = config.BOT_IDENTITY
        self._login = identity.get("login", None)
        self._password = identity.get("password", None)
        self._personal_access_token = identity.get("token", None)
        self._mfa_token = identity.get("mfa_token", None)
        self.team = (identity.get("team") or "").strip()
        self._scheme = identity.get("scheme", "https")
        self._port = identity.get("port", 8065)
        self.cards_hook = identity.get("cards_hook", None)
        if self.cards_hook:
            log.warning(
                "BOT_IDENTITY['cards_hook'] is deprecated and no longer used; "
                "cards are now sent directly via the Mattermost Posts API."
            )
        self.url = identity.get("server").rstrip("/")
        self.insecure = identity.get("insecure", False)
        self.timeout = identity.get("timeout", DEFAULT_TIMEOUT)
        self.keepalive = identity.get("keepalive", True)
        self.teamid = ""
        self.token = ""
        self.bot_identifier = None
        self.driver = None
        self.md = md()
        self.event_handlers = {
            "posted": [self._message_event_handler],
            "status_change": [self._status_change_event_handler],
            "hello": [self._hello_event_handler],
            "user_added": [self._room_joined_event_handler],
            "user_removed": [self._room_left_event_handler],
        }
        self._get_direct_channel_cached = lru_cache(maxsize=1024)(self._create_direct_channel)
        set_active_backend(self)

    def set_message_size_limit(self, limit=16383, hard_limit=16383):
        """
        Mattermost message limit is 16383 chars. ``prepare_message_body``
        accounts for code-block fence markers within ``size_limit``.
        """
        super().set_message_size_limit(limit, hard_limit)

    @property
    def userid(self):
        return "{}".format(self.bot_identifier.userid)

    @property
    def mode(self):
        return "mattermost"

    def username_to_userid(self, name):
        """Converts a name prefixed with @ to the userid"""
        name = name.lstrip("@")
        try:
            user = self.driver.users.get_user_by_username(username=name)
        except ResourceNotFound:
            user = None
        if user is None or "id" not in user:
            raise UserDoesNotExistError("Cannot find user {}".format(name))
        return user["id"]

    def register_handler(self, event, handler):
        if event not in self.event_handlers:
            self.event_handlers[event] = []
        self.event_handlers[event].append(handler)

    async def mattermost_event_handler(self, payload):
        if not payload:
            return

        payload = json.loads(payload)
        if "event" not in payload:
            log.debug("Message contains no event: {}".format(payload))
            return

        event = payload["event"]
        event_handlers = self.event_handlers.get(event)

        if event_handlers is None:
            log.debug("No event handlers available for {}, ignoring.".format(event))
            return
        # noinspection PyBroadException
        for event_handler in event_handlers:
            try:
                event_handler(payload)
            except Exception:
                log.exception("{} event handler raised an exception".format(event))

    def _room_joined_event_handler(self, message):
        log.debug("User added to channel")
        if message["data"]["user_id"] == self.userid:
            self.callback_room_joined(self)

    def _room_left_event_handler(self, message):
        log.debug("User removed from channel")
        if message["broadcast"]["user_id"] == self.userid:
            self.callback_room_left(self)

    def _message_event_handler(self, message):
        log.debug(message)
        data = message["data"]

        # In some cases (direct messages) team_id is an empty string
        if data["team_id"] != "" and self.teamid != data["team_id"]:
            log.info("Message came from another team ({}), ignoring...".format(data["team_id"]))
            return

        broadcast = message["broadcast"]

        if "channel_id" in data:
            channelid = data["channel_id"]
        elif "channel_id" in broadcast:
            channelid = broadcast["channel_id"]
        else:
            log.error("Couldn't find a channelid for event {}".format(message))
            return

        channel_type = data["channel_type"]

        if channel_type != "D":
            channel = data["channel_name"]
        else:
            channel = channelid

        text = ""
        post_id = ""
        file_ids = None
        userid = None

        post = {}
        if "post" in data:
            post = json.loads(data["post"])
            text = post["message"]
            userid = post["user_id"]
            if "file_ids" in post:
                file_ids = post["file_ids"]
            post_id = post["id"]
            if "type" in post and post["type"] == "system_add_remove":
                log.info("Ignoring message from System")
                return

        if "user_id" in data:
            userid = data["user_id"]

        if not userid:
            log.error("No userid in event {}".format(message))
            return

        mentions = []
        if "mentions" in data:
            # TODO: Only user, not channel mentions are in here at the moment
            mentions = self.mentions_build_identifier(json.loads(data["mentions"]))

        # Thread root post id
        root_id = post.get("root_id", "")
        if root_id == "":
            root_id = post_id

        team_path = self.team if self.team else "_redirect"
        msg = Message(
            text,
            extras={
                "id": post_id,
                "root_id": root_id,
                "mattermost_event": message,
                "url": "{scheme:s}://{domain:s}:{port:s}/{teamname:s}/pl/{postid:s}".format(
                    scheme=self.driver.options["scheme"],
                    domain=self.driver.options["url"],
                    port=str(self.driver.options["port"]),
                    teamname=team_path,
                    postid=post_id,
                ),
            },
        )
        if file_ids:
            msg.extras["attachments"] = file_ids

        # TODO: Slack handles bots here, but I am not sure if bot users is a concept in mattermost
        sender_name = data.get("sender_name")
        if channel_type == "D":
            msg.frm = MattermostPerson(
                self.driver,
                userid=userid,
                channelid=channelid,
                teamid=self.teamid,
                username=sender_name,
            )
            msg.to = MattermostPerson(
                self.driver,
                userid=self.bot_identifier.userid,
                channelid=channelid,
                teamid=self.teamid,
            )
        elif channel_type == "O" or channel_type == "P":
            msg.frm = MattermostRoomOccupant(
                self.driver,
                userid=userid,
                channelid=channelid,
                teamid=self.teamid,
                bot=self,
                username=sender_name,
            )
            msg.to = MattermostRoom(channel, teamid=self.teamid, bot=self)
        else:
            log.warning("Unknown channel type '{}'! Unable to handle {}.".format(channel_type, channel))
            return

        self.callback_message(msg)

        if mentions:
            self.callback_mention(msg, mentions)

    def _status_change_event_handler(self, message):
        """Event handler for the 'presence_change' event"""
        idd = MattermostPerson(self.driver, message["data"]["user_id"])
        status = message["data"]["status"]
        if status == "online":
            status = ONLINE
        elif status == "away":
            status = AWAY
        else:
            log.error("It appears the Mattermost API changed, I received an unknown status type %s" % status)
            status = ONLINE
        self.callback_presence(Presence(identifier=idd, status=status))

    def _hello_event_handler(self, message):
        """Event handler for the 'hello' event"""
        self.reset_reconnection_count()
        self.connect_callback()
        self.callback_presence(Presence(identifier=self.bot_identifier, status=ONLINE))

    def _create_direct_channel(self, userid, other_user_id):
        try:
            return self.driver.channels.create_direct_channel(options=[userid, other_user_id])
        except (InvalidOrMissingParameters, NotEnoughPermissions):
            raise RoomDoesNotExistError(
                "Could not find Direct Channel for users with ID {} and {}".format(userid, other_user_id)
            )

    def get_direct_channel(self, userid, other_user_id):
        """
        Get the direct channel to another user.
        If it does not exist, it will be created.
        """
        return self._get_direct_channel_cached(userid, other_user_id)

    def build_identifier(self, txtrep):
        """
        Convert a textual representation into a
           :class:`~MattermostPerson`, :class:`~MattermostRoom`, or :class:`~MattermostRoomOccupant`

        Supports strings with the following formats::

                @username
                ~channelname
                ~channelname/username
                userid
        """
        txtrep = txtrep.strip()
        if not txtrep:
            raise ValueError("Invalid or unsupported Mattermost identifier: %s" % txtrep)

        if txtrep.startswith("~"):
            body = txtrep[1:]
            if "/" in body:
                channelname, username = body.split("/", 1)
                username = username.lstrip("@")
                if not channelname or not username:
                    raise ValueError("Invalid or unsupported Mattermost identifier: %s" % txtrep)
                channelid = self.channelname_to_channelid(channelname)
                userid = self.username_to_userid(username)
                if channelid is not None and userid is not None:
                    return MattermostRoomOccupant(
                        self.driver,
                        teamid=self.teamid,
                        userid=userid,
                        channelid=channelid,
                        bot=self,
                        username=username,
                    )
            else:
                if not body:
                    raise ValueError("Invalid or unsupported Mattermost identifier: %s" % txtrep)
                channelid = self.channelname_to_channelid(body)
                if channelid is not None:
                    return MattermostRoom(channelid=channelid, teamid=self.teamid, bot=self)
        else:
            username = None
            if txtrep.startswith("@"):
                username = txtrep[1:]
                if not username:
                    raise ValueError("Invalid or unsupported Mattermost identifier: %s" % txtrep)
                userid = self.username_to_userid(username)
            else:
                userid = txtrep

            if userid is not None:
                if self.bot_identifier is not None and userid == self.bot_identifier.userid:
                    return MattermostPerson(
                        self.driver,
                        userid=userid,
                        channelid=self.bot_identifier.channelid,
                        teamid=self.teamid,
                        username=username,
                    )
                return MattermostPerson(
                    self.driver,
                    userid=userid,
                    channelid=self.get_direct_channel(self.userid, userid)["id"],
                    teamid=self.teamid,
                    username=username,
                )
        raise ValueError("Invalid or unsupported Mattermost identifier: %s" % txtrep)

    def mentions_build_identifier(self, mentions):
        identifier = []
        for mention in mentions:
            if mention != self.bot_identifier.userid:
                identifier.append(self.build_identifier(mention))
        return identifier

    def serve_once(self):
        self.driver = TypedDriver(
            options={
                "scheme": self._scheme,
                "url": self.url,
                "port": self._port,
                "verify": not self.insecure,
                "timeout": self.timeout,
                "keepalive": self.keepalive,
                "login_id": self._login,
                "password": self._password,
                "token": self._personal_access_token,
                "mfa_token": self._mfa_token,
            }
        )
        self.driver.login()

        if self.team:
            try:
                self.teamid = self.driver.teams.get_team_by_name(team_name=self.team)["id"]
            except (ResourceNotFound, NotEnoughPermissions) as err:
                msg = (
                    f"Could not access Mattermost team '{self.team}'. "
                    "Verify the team name exists and that the bot account is a member of the team, "
                    "or omit 'team' from BOT_IDENTITY to run in direct-message-only mode."
                )
                log.error(msg)
                raise RuntimeError(msg) from err
        else:
            self.teamid = ""
            log.info(
                "No team configured in BOT_IDENTITY; running in direct-message-only mode "
                "(team channel operations are unavailable)."
            )
        userid = self.driver.users.get_user(user_id="me")["id"]

        self.token = self.driver.client.token

        self.bot_identifier = MattermostPerson(self.driver, userid=userid, teamid=self.teamid)

        # noinspection PyBroadException
        try:
            try:
                asyncio.get_event_loop()
            except RuntimeError:
                asyncio.set_event_loop(asyncio.new_event_loop())
            self.driver.init_websocket(event_handler=self.mattermost_event_handler)
        except KeyboardInterrupt:
            log.info("Interrupt received, shutting down..")
            return True
        except Exception:
            log.exception("Error reading from RTM stream:")
        finally:
            log.debug("Triggering disconnect callback")
            self.disconnect_callback()

    def _prepare_message(self, message):
        to_name = "<unknown>"
        if message.is_group:
            to_channel_id = message.to.id
            if message.to.name:
                to_name = message.to.name
            else:
                self.channelid_to_channelname(channelid=to_channel_id)
        else:
            to_name = message.to.username

            if isinstance(message.to, RoomOccupant):  # private to a room occupant -> this is a divert to private !
                log.debug("This is a divert to private message, sending it directly to the user.")
                channel = self.get_direct_channel(self.userid, self.username_to_userid(to_name))
                to_channel_id = channel["id"]
            else:
                to_channel_id = message.to.channelid
        return to_name, to_channel_id

    def send_message(self, message):
        super().send_message(message)
        try:
            to_name, to_channel_id = self._prepare_message(message)

            message_type = "direct" if message.is_direct else "channel"
            log.debug("Sending %s message to %s (%s)" % (message_type, to_name, to_channel_id))

            body = self.md.convert(message.body)
            log.debug("Message size: %d" % len(body))

            parts = self.prepare_message_body(body, self.message_size_limit)

            root_id = None
            if message.parent is not None:
                root_id = message.parent.extras.get("root_id")

            for part in parts:
                self.driver.posts.create_post(
                    channel_id=to_channel_id,
                    message=part,
                    root_id=root_id,
                )
        except (InvalidOrMissingParameters, NotEnoughPermissions):
            log.exception(
                "An exception occurred while trying to send the following message to %s: %s" % (to_name, message.body)
            )

    @staticmethod
    def _card_fallback_text(card: Card) -> str:
        """Build plain-text fallback summary for Mattermost attachment notifications."""
        if card.summary:
            return card.summary
        if card.title:
            return card.title
        if card.body:
            return card.body
        if card.fields:
            parts = [f"{key}: {value}" if value is not None else str(key) for key, value in card.fields]
            if parts:
                return ", ".join(parts)
        if card.link:
            return card.link
        if card.image:
            return card.image
        return ""

    def send_card(self, card: Card):
        if isinstance(card.to, RoomOccupant):
            card.to = card.to.room

        to_humanreadable, to_channel_id = self._prepare_message(card)

        attachment = {}
        if card.summary:
            attachment["pretext"] = card.summary
        if card.title:
            attachment["title"] = card.title
        if card.link:
            attachment["title_link"] = card.link
        if card.image:
            attachment["image_url"] = card.image
        if card.thumbnail:
            attachment["thumb_url"] = card.thumbnail
        attachment["text"] = self.md.convert(card.body) if card.body else ""

        fallback = self._card_fallback_text(card)
        if fallback:
            attachment["fallback"] = fallback

        if card.color:
            attachment["color"] = COLORS[card.color] if card.color in COLORS else card.color

        if card.fields:
            attachment["fields"] = [{"title": key, "value": value, "short": True} for key, value in card.fields]

        root_id = None
        if card.parent is not None:
            root_id = card.parent.extras.get("root_id")

        props = {"attachments": [attachment]}

        try:
            log.debug("Sending card to %s (%s):\n%s", to_humanreadable, to_channel_id, props)
            self.driver.posts.create_post(
                channel_id=to_channel_id,
                message="",
                root_id=root_id,
                props=props,
            )
        except (
            InvalidOrMissingParameters,
            NotEnoughPermissions,
            ContentTooLarge,
            FeatureDisabled,
            NoAccessTokenProvided,
        ):
            log.exception("An exception occurred while trying to send a card to %s.[%s]" % (to_humanreadable, card))

    def _resolve_stream_channel(self, identifier: Identifier) -> str:
        if isinstance(identifier, MattermostRoom):
            if not identifier.id:
                raise RoomDoesNotExistError(f"Cannot resolve channel ID for room {identifier}")
            return identifier.id
        if isinstance(identifier, MattermostRoomOccupant):
            return identifier.channelid
        if isinstance(identifier, MattermostPerson):
            if identifier.channelid:
                return identifier.channelid
            return self.get_direct_channel(self.userid, identifier.userid)["id"]
        raise ValueError(f"Unsupported stream recipient: {identifier!r}")

    def _mattermost_upload(self, stream: Stream) -> None:
        """Perform a file upload defined in an Errbot Stream."""
        try:
            stream.accept()
            channel_id = self._resolve_stream_channel(stream.identifier)
            filename = stream.name
            if not filename:
                raw_name = getattr(stream.raw, "name", None)
                if isinstance(raw_name, (str, bytes, os.PathLike)):
                    filename = os.path.basename(os.fsdecode(raw_name))
            filename = filename or "file"

            file_payload = (filename, stream, stream.stream_type) if stream.stream_type else (filename, stream)
            resp = self.driver.files.upload_file(files=file_payload, channel_id=channel_id)
            file_infos = resp.get("file_infos") if isinstance(resp, dict) else None
            if not file_infos:
                log.error("File upload response missing file_infos for %s: %s", filename, resp)
                stream.error()
                return

            file_info = file_infos[0]
            if "size" in file_info:
                stream.ack_data(file_info["size"])

            self.driver.posts.create_post(
                channel_id=channel_id,
                message="",
                file_ids=[file_info["id"]],
            )
            stream.success()
        except Exception:
            log.exception("Upload of %s to %s failed.", stream.name, stream.identifier)
            stream.error()

    def send_stream_request(
        self,
        user: Identifier,
        fsource: BinaryIO,
        name: str = None,
        size: int = None,
        stream_type: str = None,
    ) -> Stream:
        """
        Starts a file transfer to a user or room.

        :param user: Identifier of the person or room to send the file to.
        :param fsource: File-like binary object to upload.
        :param name: Optional filename for the uploaded file.
        :param size: Optional expected size in bytes (informational).
        :param stream_type: Optional MIME type for the uploaded file.
        :return: Stream object on which upload status can be monitored.
        """
        stream = Stream(user, fsource, name, size, stream_type)
        log.debug(
            "Requesting upload of %s to %s (size hint: %s, stream type: %s).",
            name,
            user,
            size,
            stream_type,
        )
        if getattr(self, "thread_pool", None) is not None:
            self.thread_pool.apply_async(self._mattermost_upload, (stream,))
        else:
            self._mattermost_upload(stream)
        return stream

    def prepare_message_body(self, body, size_limit):
        """
        Returns the parts of a message chunked and ready for sending.
        Args:
                body (str)
                size_limit (int): chunk the body into sizes capped at this maximum
        Returns:
                [str]
        """
        if size_limit <= 0:
            raise ValueError("size_limit must be positive")
        if not body:
            return [""]

        lines = body.splitlines(keepends=True)
        parts = []
        current = ""
        open_fence = None  # (fence_char, fence_len, reopen_line)
        open_fence_raw_line = ""
        pending_reopen = False
        fence_has_content = False

        def _reopen_prefix(fence):
            fence_char, fence_len, reopen_line = fence
            marker = fence_char * fence_len
            # Leave room for at least 1 content character plus closing fence (`\n<marker>\n`)
            if len(reopen_line) + len(marker) + 2 < size_limit:
                return reopen_line
            minimal = f"{marker}\n"
            if len(minimal) + len(marker) + 2 < size_limit:
                return minimal
            return None

        def _flush_open_fence():
            nonlocal current, open_fence_raw_line, pending_reopen, fence_has_content
            marker = open_fence[0] * open_fence[1]
            if current and (fence_has_content or current != open_fence_raw_line):
                parts.append(current + _closing_fence_suffix(current, marker))
            current = ""
            open_fence_raw_line = ""
            pending_reopen = True
            fence_has_content = False

        for idx, line in enumerate(lines):
            if open_fence is None:
                matched_fence = _match_open_fence(line)
                if matched_fence is not None:
                    fence_char, fence_len, _ = matched_fence
                    marker = fence_char * fence_len
                    close_after_open = len(_closing_fence_suffix(line, marker))
                    # Look ahead so we don't append an orphan opening fence at the
                    # bottom of a nearly full chunk when the next line won't fit.
                    next_line = lines[idx + 1] if idx + 1 < len(lines) else ""
                    if next_line and not _is_closing_fence(next_line, fence_char, fence_len):
                        needed = len(line) + len(next_line) + len(_closing_fence_suffix(next_line, marker))
                    else:
                        needed = len(line) + len(next_line) + (0 if next_line else close_after_open)

                    if current and len(current) + needed > size_limit:
                        parts.append(current)
                        current = ""

                    if len(current) + len(line) + close_after_open <= size_limit:
                        current += line
                        open_fence = matched_fence
                        open_fence_raw_line = line
                        pending_reopen = False
                        fence_has_content = False
                        continue

                    if current:
                        parts.append(current)
                        current = ""
                    reopen_line = _reopen_prefix(matched_fence)
                    if reopen_line is None:
                        return list(split_string_after(body, size_limit))
                    current = reopen_line
                    open_fence = matched_fence
                    open_fence_raw_line = reopen_line
                    pending_reopen = False
                    fence_has_content = False
                    continue

                if len(current) + len(line) <= size_limit:
                    current += line
                else:
                    if current:
                        parts.append(current)
                        current = ""
                    if len(line) <= size_limit:
                        current = line
                    else:
                        chunks = list(split_string_after(line, size_limit))
                        parts.extend(chunks[:-1])
                        current = chunks[-1]
            else:
                fence_char, fence_len, _ = open_fence
                marker = fence_char * fence_len

                if _is_closing_fence(line, fence_char, fence_len):
                    if pending_reopen:
                        # Previous chunk was already flushed and closed; avoid emitting
                        # an empty fence-only chunk.
                        open_fence = None
                        open_fence_raw_line = ""
                        pending_reopen = False
                        fence_has_content = False
                    elif len(current) + len(line) <= size_limit:
                        current += line
                        open_fence = None
                        open_fence_raw_line = ""
                        fence_has_content = False
                    else:
                        if current:
                            parts.append(current + _closing_fence_suffix(current, marker))
                        current = ""
                        open_fence = None
                        open_fence_raw_line = ""
                        pending_reopen = False
                        fence_has_content = False
                    continue

                reopen = _reopen_prefix(open_fence)
                if reopen is None:
                    return list(split_string_after(body, size_limit))

                close_len = len(_closing_fence_suffix(line, marker))
                prefix = reopen if pending_reopen else ""

                if len(current) + len(prefix) + len(line) + close_len <= size_limit:
                    if pending_reopen:
                        current = reopen
                        open_fence_raw_line = reopen
                        pending_reopen = False
                    current += line
                    fence_has_content = True
                else:
                    if not pending_reopen:
                        _flush_open_fence()

                    if len(reopen) + len(line) + close_len <= size_limit:
                        current = reopen + line
                        open_fence_raw_line = reopen
                        pending_reopen = False
                        fence_has_content = True
                    else:
                        max_content = size_limit - len(reopen) - (len(marker) + 2)
                        if max_content <= 0:
                            return list(split_string_after(body, size_limit))
                        chunks = _split_code_line(line, max_content, fence_char, fence_len)
                        for chunk in chunks[:-1]:
                            parts.append(reopen + chunk + _closing_fence_suffix(chunk, marker))
                        last_chunk = chunks[-1]
                        current = reopen + last_chunk
                        open_fence_raw_line = reopen
                        pending_reopen = False
                        fence_has_content = True

        if current:
            if open_fence is not None:
                marker = open_fence[0] * open_fence[1]
                parts.append(current + _closing_fence_suffix(current, marker))
            else:
                parts.append(current)

        return parts or [""]

    def change_presence(self, status: str = ONLINE, message: str = ""):
        pass  # Mattermost does not have a request/websocket event to change the presence

    def is_from_self(self, message: Message):
        return self.bot_identifier.userid == message.frm.userid

    def shutdown(self):
        if self.driver is not None:
            self.driver.disconnect()
            self.driver.logout()
            self.driver.close()
        if get_active_backend() is self:
            set_active_backend(None)
        super().shutdown()

    def query_room(self, room):
        """Room can either be a name or a channelid"""
        room = room.strip()
        if room.startswith("~"):
            return MattermostRoom(name=room, teamid=self.teamid, bot=self)

        mm_room = MattermostRoom(name=room, teamid=self.teamid, bot=self)
        if mm_room._id is None:
            try:
                return MattermostRoom(channelid=room, teamid=self.teamid, bot=self)
            except RoomDoesNotExistError:
                pass
        return mm_room

    def prefix_groupchat_reply(self, message: Message, identifier):
        super().prefix_groupchat_reply(message, identifier)
        message.body = "@{0}: {1}".format(identifier.nick, message.body)

    def build_reply(self, message, text=None, private=False, threaded=False):
        response = self.build_message(text)
        response.frm = self.bot_identifier
        if private:
            response.to = message.frm
        else:
            response.to = message.frm.room if isinstance(message.frm, RoomOccupant) else message.frm

        if threaded:
            response.extras["root_id"] = message.extras.get("root_id")
            self.driver.posts.get_post(post_id=message.extras.get("root_id"))
            response.parent = message

        return response

    def get_public_channels(self):
        if not self.teamid:
            return []
        channels = []
        page = 0
        channel_page_limit = 200
        while True:
            channel_list = self.driver.channels.get_public_channels_for_team(
                team_id=self.teamid,
                page=page,
                per_page=channel_page_limit,
            )
            if len(channel_list) == 0:
                break
            else:
                channels.extend(channel_list)
            page += 1
        return channels

    def channels(self, joined_only=False):
        if not self.teamid:
            return []
        channels = []
        channels.extend(self.driver.channels.get_channels_for_team_for_user(user_id=self.userid, team_id=self.teamid))
        if not joined_only:
            public_channels = self.get_public_channels()
            for channel in public_channels:
                if channel not in channels:
                    channels.append(channel)
        return channels

    def rooms(self):
        """Return public and private channels, but no direct channels"""
        rooms = self.channels(joined_only=True)
        channels = [channel for channel in rooms if channel["type"] != "D"]
        return [MattermostRoom(channelid=channel["id"], teamid=channel["team_id"], bot=self) for channel in channels]

    def channelid_to_channelname(self, channelid):
        """Convert the channelid in the current team to the channel name"""
        try:
            channel = self.driver.channels.get_channel(channel_id=channelid)
        except ResourceNotFound:
            channel = {}
        if "name" not in channel:
            raise RoomDoesNotExistError(
                "No channel with ID {} exists in team with ID {}".format(channelid, self.teamid)
            )
        return channel["name"]

    def channelname_to_channelid(self, name):
        """Convert the channelname in the current team to the channel id"""
        if not self.teamid:
            raise RoomDoesNotExistError(f"Cannot resolve channel {name!r}: no team configured in BOT_IDENTITY.")
        try:
            channel = self.driver.channels.get_channel_by_name(team_id=self.teamid, channel_name=name)
        except ResourceNotFound:
            channel = {}
        if "id" not in channel:
            raise RoomDoesNotExistError("No channel with name {} exists in team with ID {}".format(name, self.teamid))
        return channel["id"]

    def __hash__(self):
        return 0  # This is a singleton anyway
