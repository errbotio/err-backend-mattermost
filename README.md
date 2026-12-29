# Mattermost backend for Errbot

This is the [Mattermost](https://mattermost.com/) backend for [Errbot](https://errbot.io/).

## Documentation

Visit the [official documentation](https://err-backend-mattermost.readthedocs.io/) where you'll find information on the following topics:

- [Installation](https://err-backend-mattermost.readthedocs.io/en/latest/installation.html)
- [Configuration](https://err-backend-mattermost.readthedocs.io/en/latest/configuration.html)
- [User Guide](https://err-backend-mattermost.readthedocs.io/en/latest/user_guide.html)
- [Developer Guide](https://err-backend-mattermost.readthedocs.io/en/latest/developer_guide.html)

## Installation

### Using `pip` (entry point package)

```bash
pip install err-backend-mattermost
```

Or install directly from GitHub:

```bash
pip install git+https://github.com/errbotio/err-backend-mattermost.git
```

Errbot will automatically discover the backend via the `errbot.backend_plugins` entry point.

### Using `BOT_EXTRA_BACKEND_DIR`

Alternatively, clone this repository and point `BOT_EXTRA_BACKEND_DIR` in your Errbot `config.py` to the directory containing the backend:

```python
BOT_EXTRA_BACKEND_DIR = "/path/to/err-backend-mattermost/src"
```

## Configuration

Set `BACKEND` and `BOT_IDENTITY` in your Errbot `config.py`:

```python
BACKEND = "Mattermost"

# Only needed if not installed as a Python package via pip
# BOT_EXTRA_BACKEND_DIR = "/path/to/err-backend-mattermost/src"

BOT_ADMINS = ("@yourname",)  # Names need the @ in front!

BOT_IDENTITY = {
    # Required
    "server": "mattermost.server.com",
    # For authentication, use either a personal access token / bot token:
    "token": "YourPersonalAccessToken",
    # Or login credentials:
    # "login": "bot@example.com",
    # "password": "botpassword",
    # Optional
    "team": "nameoftheteam",  # Required for team channels; omit or leave empty for DM-only mode
    "insecure": False,  # Set to True for self-signed certificates
    "scheme": "https",  # Default: "https"
    "port": 8065,  # Default: 8065
    "timeout": 30,  # Default: 30 seconds
    "keepalive": True,  # Default: True (automatically reconnect websocket)
}
```

> **DM-only bots:** Omit `"team"` (or set `"team": ""`) and keep `CHATROOM_PRESENCE = ()` if your bot only handles direct messages and does not belong to a Mattermost team. See the [Configuration documentation](https://err-backend-mattermost.readthedocs.io/en/latest/configuration.html) for details and trade-offs.

## Testing & Development

Requires Python 3.12 or newer.

1. Create a virtual environment and install the backend with development dependencies:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install ".[dev]"
   ```

2. Run the test suite:

   ```bash
   pytest -v
   ```

3. Run linting, import sorting, and formatting checks (or install the git pre-commit hook):

   ```bash
   ruff check .
   ruff format --check .
   ```

   To run checks automatically before every commit:

   ```bash
   pre-commit install
   pre-commit run --all-files
   ```
