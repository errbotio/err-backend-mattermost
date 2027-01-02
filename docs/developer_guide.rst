.. _developer_guide:

Developer Guide
========================================================================

The process for contributing to the mattermost backend follows the traditional github methodology.

1. Fork the github project to your github account.
2. Clone the forked repository to your development machine.
3. Create a branch for changes in your locally cloned repository.
4. Develop feature/fix/change in your branch.
5. Push work from your branch to your forked repository
6. Open pull request from your forked repository to the official err-backend-mattermost repository.


Threaded File Uploads (Experimental)
------------------------------------------------------------------------

``send_stream_request()`` accepts an optional ``in_reply_to`` parameter so plugins can
upload files directly into a Mattermost thread. When ``in_reply_to`` carries a
``root_id`` in ``msg.extras``, the uploaded file post is attached to that thread.

.. code-block:: python

    import io
    from errbot import BotPlugin, botcmd


    class ReportPlugin(BotPlugin):
        @botcmd
        def report(self, msg, args):
            """Upload a report in reply to the triggering message."""
            target = msg.frm.room if msg.is_group else msg.frm
            self.send_stream_request(
                target,
                io.BytesIO(b"report contents\n"),
                name="report.txt",
                stream_type="text/plain",
                in_reply_to=msg,
            )

.. note::

    Passing ``in_reply_to`` through ``BotPlugin.send_stream_request()`` requires an
    ``errbot`` core release with ``in_reply_to`` stream support. On older ``errbot``
    releases, plugins can call ``self._bot.send_stream_request(..., in_reply_to=msg)``
    directly. Because uploads may run asynchronously, pass an in-memory stream (such as
    ``io.BytesIO``) or keep the file handle open until the transfer finishes.
