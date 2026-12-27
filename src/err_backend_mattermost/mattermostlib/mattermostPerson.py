import logging
import weakref

from errbot.backends.base import Person, RoomOccupant

log = logging.getLogger("errbot.backends.mattermost.person")

_active_backend_ref: weakref.ReferenceType | None = None


def set_active_backend(backend) -> None:
    """Register the active MattermostBackend weakly so unpickled identifiers can re-attach."""
    global _active_backend_ref
    _active_backend_ref = weakref.ref(backend) if backend is not None else None


def get_active_backend():
    """Return the active MattermostBackend instance if still alive, else None."""
    return _active_backend_ref() if _active_backend_ref is not None else None


class MattermostPerson(Person):
    """
    A Person in Mattermost
    """

    def __init__(self, driver, userid=None, channelid=None, teamid=None, username=None):
        self._userid = userid
        self._channelid = channelid
        self._teamid = teamid
        self._driver = driver

        # caching attributes in order to prevent excessive http requests
        self._username = username.lstrip("@") or None if username else None
        self._fullname = None  # initialized if self.fullname called at least once
        self._email = None  # initialized if self.email called at least once

    def __getstate__(self):
        if self._username is None and self._driver is not None:
            try:
                self._username = self.get_username()
            except Exception:
                log.debug("Unable to resolve username before pickling %s", self._userid, exc_info=True)
        state = self.__dict__.copy()
        state["_driver"] = None
        return state

    def __setstate__(self, state):
        self.__dict__.update(state)
        backend = get_active_backend()
        self._driver = backend.driver if backend is not None else None

    @property
    def userid(self) -> str:
        return self._userid

    @property
    def username(self) -> str:
        if self._username is None:
            self._username = self.get_username()
        return self._username

    def get_username(self) -> str:
        if self._driver is None:
            return "<{}>".format(self._userid)
        user = self._driver.users.get_user(user_id=self.userid)
        if "username" not in user:
            log.error("Can't find username for user with ID {}".format(self._userid))
            return "<{}>".format(self._userid)
        return user["username"]

    @property
    def email(self) -> str:
        if self._email is None:
            self._email = self.get_email()
        return self._email

    def get_email(self) -> str:
        if self._driver is None:
            return ""
        user = self._driver.users.get_user(user_id=self.userid)
        return user.get("email", "")

    @property
    def teamid(self) -> str:
        return self._teamid

    @property
    def channelid(self) -> str:
        return self._channelid

    @property
    def nick(self) -> str:
        return self.username

    @property
    def client(self) -> str:
        return self._channelid

    @property
    def domain(self) -> str:
        if self._driver is None:
            return ""
        return self._driver.client.url

    @property
    def fullname(self) -> str:
        if self._fullname is None:
            self._fullname = self.get_fullname()
        return self._fullname

    def get_fullname(self):
        if self._driver is None:
            return ""
        user = self._driver.users.get_user(user_id=self.userid)

        fullname = user.get("first_name", "")
        if fullname == "":
            log.warning("No first name for user with ID {}".format(self._userid))

        fullname += " {}".format(user.get("last_name", ""))
        if fullname == "{} ".format(user.get("first_name", "")):
            log.warning("No surname for user with ID {}".format(self._userid))
            fullname = fullname.strip()

        return f"{fullname}"

    @property
    def person(self):
        return "@{}".format(self.username)

    @property
    def aclattr(self):
        return "@{}".format(self.username)

    def __unicode__(self):
        return "@{}".format(self.username)

    def __str__(self):
        return self.__unicode__()

    def __eq__(self, other):
        if not isinstance(other, MattermostPerson) or isinstance(other, RoomOccupant):
            log.warning("Tried to compare a MattermostPerson with a %s", type(other))
            return False
        return other.userid == self.userid

    def __hash__(self):
        return hash(self._userid)
