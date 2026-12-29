.. _configuration:

Configuration
========================================================================

To configure mattermost as errbot's backend, you must edit `config.py`, which is created as part of the errbot initialisation process or downloaded from the official errbot documentation.


.. code-block:: python

    BACKEND = 'Mattermost'
    # Only needed if not installed via pip:
    # BOT_EXTRA_BACKEND_DIR = '/path/to/err-backend-mattermost/src'

    BOT_ADMINS = ('@yourname',)  # Names need the @ in front!

    BOT_IDENTITY = {
        # Required
        "server": "mattermost.server.com",
        # For the login, either
        "login": "bot@email.de",
        "password": "botpassword",
        # Or, if you have a personal access token
        "token": "YourPersonalAccessToken",
        # Optional
        "team": "nameoftheteam",            # Required for team channels; omit or leave empty for DM-only mode
        "insecure": False,                  # Default = False. Set to true for self signed certificates
        "scheme": "https",                  # Default = https
        "port": 8065,                       # Default = 8065
        "timeout": 30,                      # Default = 30. If the web server disconnects idle connections later/earlier change this value
        "keepalive": True                   # Default = True. Automatically reconnect websocket on disconnect
    }


.. note:: The above configuration example only shows mattermost settings, but all errbot configuration settings.  Use the official errbot documentation to complete the above example.

.. important:: Some Mattermost actions can only be performed with administrator rights.  If the bot has problems performing an action, check the bot account permissions and grant the appropriate rights.


Team vs. Direct-Message-Only Mode
------------------------------------------------------------------------

``BOT_IDENTITY["team"]`` is optional, depending on how your bot interacts with Mattermost:

- **Single-team mode** (set ``team``): Use this if your bot participates in public or
  private channels, uses ``CHATROOM_PRESENCE``, resolves ``~channelname`` identifiers,
  or calls room-listing APIs (``rooms()``, ``channels()``, ``query_room()``). The bot
  account must be a member of that team (or a Mattermost system admin); otherwise
  startup fails with an error explaining that the team could not be accessed.
- **DM-only mode** (omit ``team`` or set it to ``""``): Use this if your bot only sends
  and receives direct messages (for example, a notification or helpdesk bot) and does
  not need to be added to any Mattermost team.

Example DM-only configuration:

.. code-block:: python

    BACKEND = "Mattermost"
    BOT_ADMINS = ("@yourname",)
    CHATROOM_PRESENCE = ()

    BOT_IDENTITY = {
        "server": "mattermost.server.com",
        "token": "YourPersonalAccessToken",
        # Omit "team" (or set "team": "") to run in DM-only mode
    }

.. note::

   In DM-only mode:

   - Direct messages work normally (including ``send_message()``, ``send_card()``, and
     ``send_stream_request()``), and incoming message URLs use Mattermost's team-agnostic
     ``/_redirect/pl/<post_id>`` permalink format.
   - Channel messages from teams are ignored (the backend does not operate across
     multiple teams).
   - ``rooms()``, ``channels()``, and ``get_public_channels()`` return an empty list,
     and looking up ``~channelname`` raises ``RoomDoesNotExistError``. Keep
     ``CHATROOM_PRESENCE = ()``.
