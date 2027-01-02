# Changelog
All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](http://keepachangelog.com/en/1.0.0/)
and this project adheres to [Semantic Versioning](http://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
  - Support experimental `in_reply_to` threaded file uploads in `send_stream_request()` and document usage in `docs/developer_guide.rst` (#71).
  - Make `BOT_IDENTITY["team"]` optional for DM-only bots and improve startup error messages when a configured team cannot be accessed (#54, #70).
  - Add `send_stream_request()` support for uploading and posting files to rooms and users (#31, #69).
  - Add Read the Docs and Sphinx configuration (#58, #59).
  - Add Python 3.12–3.14 support, GitHub Actions CI, pre-commit Ruff config, and test suite (#63).

### Changed
  - Send cards via Mattermost Posts API (`props.attachments`) instead of incoming webhooks; deprecate `cards_hook` (#45, #68).
  - Migrate from `mattermostdriver` to `mattermostautodriver` and enable WebSocket keepalive reconnection (#57, #62, #65).
  - Modernize packaging (`pyproject.toml`, `errbot.backends` entry point, and `err_backend_mattermost` package layout) (#63).
  - Replace deprecated `@asyncio.coroutine` with `async def` for Python 3.10+ compatibility (#61).

### Fixed
  - Fix long message and code-block splitting (e.g., `!log tail 200`) to strictly enforce `size_limit` and track CommonMark fences (#8, #67).
  - Fix identifier round-tripping, equality/hashing, and `pickle`/`ShelfStoragePlugin` compliance (#14, #64).

##  [3.0.0] 2021-10-20

### Added
  - restructured code to use source layout for pypi packaging.
  - documentation added for readthedocs.

### Changed

### Removed


##  [2.1.0] 2021-11-27

### Added
  - create or use thread when sending message with `in_reply_to`.
  - support of `DIVERT_TO_THREAD` option.
  - ability to define custom event handlers.
  - email field to Person object.
  - cache attributes in order to prevent excessive http requests for Person object.
  
### Changed
  - room occupant no longer processed as list type.
  - code formatted with black.
  - message size limt to 16377 characters.
  - return any combination of first name/surname for Person.fullname without trailing or leading space.
  - moved project to official errbotio organisation https://github.com/errbotio/errbot-mattermost-backend.git
  
### Removed


##  [2.0.2] 2017-11-27

### Added

### Changed
  - channelid to be optional to join a room.
  
### Removed
