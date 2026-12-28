.. _user_guide:

User Guide
========================================================================

.. contents:: :local:

Identifiers
------------------------------------------------------------------------

``build_identifier()`` supports the following identifier formats for ``MattermostPerson``,
``MattermostRoom``, and ``MattermostRoomOccupant``:

::

        @username                -> Person
        userid                   -> Person (raw Mattermost user ID)
        ~channelname             -> Room
        ~channelname/username    -> RoomOccupant (also accepts ~channelname/@username)

``query_room()`` accepts ``~channelname``, a plain channel name, or a raw channel ID.


Cards/Attachments
------------------------------------------------------------------------

Cards are sent as native Mattermost message attachments via the Mattermost Posts API
(``POST /api/v4/posts`` with ``props.attachments``). No incoming webhook configuration
is required, and cards work in channels, direct messages, and threaded replies.

.. note::

   The legacy ``cards_hook`` option in ``BOT_IDENTITY`` is deprecated and no longer used.


Streams / File Uploads
------------------------------------------------------------------------

Plugins can send files to a Mattermost room, room occupant, or user via Errbot's
``send_stream_request(user, fsource, name=None, size=None, stream_type=None)`` API.
Files are uploaded through ``POST /api/v4/files`` and attached to a post in the
target channel.

.. code-block:: python

    import io
    from errbot import BotPlugin, botcmd


    class ReportPlugin(BotPlugin):
        @botcmd
        def send_report(self, msg, args):
            """Upload an in-memory CSV file back to the caller or channel."""
            data = io.BytesIO(b"col1,col2\n1,2\n")
            self.send_stream_request(
                msg.frm,
                data,
                name="report.csv",
                stream_type="text/csv",
            )

            # Or send a file from disk to a specific channel:
            room = self.build_identifier("~town-square")
            self.send_stream_request(
                room,
                open("/path/to/report.pdf", "rb"),
                name="report.pdf",
                stream_type="application/pdf",
            )

.. note::

   When ``BOT_ASYNC = True``, uploads run in the background thread pool—avoid
   wrapping ``fsource`` in a ``with open(...)`` block that closes the file before
   the upload completes.

Incoming message attachments are exposed as Mattermost file IDs in
``msg.extras["attachments"]``.


APIv3
------------------------------------------------------------------------
Mattermost has deprecated the v3 API.  If you are still running APIv3, you're strongly encourage to upgrade.
Despite this, there is an APIv3 branch in the github repository that you can try but keep in mind that it is no longer supported and not guaranteed to work!  

.. important:: The `BOT_IDENTITY` config options are different for APIv3 and APIv4!


Known (possible) Issues
------------------------------------------------------------------------

- Channel mentions in messages aren't accounted for and it is unclear if they need to be.  If you think they should be or you've encountered an error, please open an issue against the err-backend-mattermost github repository.


F.A.Q.
------------------------------------------------------------------------

The Bot does not answer my direct messages
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
If you have multiple teams, check that you are both members of the same team!


Special thanks
------------------------------------------------------------------------

**Thanks** to http://errbot.io/ the contributors.  The mattermost backend has been derived from the backends from there.
