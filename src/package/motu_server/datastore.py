import json
import logging
import datetime
from collections import deque
from dataclasses import dataclass
from tornado.locks import Condition, Lock
from typing import Any, Optional, Protocol, Union

# The datastore is a flat map of "/"-separated paths to values (str, int or float).
DatastoreDictValues = dict[str, Union[dict, int, str, float]]
DatastoreDict = dict[str, Union[DatastoreDictValues, Any]]

logger: logging.Logger = logging.getLogger(__name__)

# How many writes are remembered so a long-polling client can be told everything it missed.
HISTORY_LIMIT = 2000


class WriteRejected(Exception):
    """A write the device would not accept, with the HTTP status to answer it with."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class Model(Protocol):
    """Device behaviour applied to a write: checks, clamping and the values the device itself derives."""

    def process(self, data: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]: ...


class ETag:
    """
    Represents an etag keeping track of updates.

    Uses a tornado.locks.Lock to ensure that updates
    are kept in sync.
    """
    def __init__(self) -> None:
        self._value:int = 0
        self._client_id: Optional[int] = None
        self.tag_lock: Lock = Lock()
        self.tag_condition: Condition = Condition()

    @property
    async def updated_by(self) -> Optional[int]:
        """
        Which client made the last update.
        """
        async with self.tag_lock:
            return self._client_id

    @property
    async def value(self) -> int:
        """
        The current value of the eTag
        """
        async with self.tag_lock:
            return self._value

    async def increment(self, client_id: Optional[int]=None) -> int:
        """
        Increment the eTag, optionally with a client
        identifier to determine which client made the update.
        Returns the new value.
        """
        async with self.tag_lock:
            self._value += 1
            # the client that made this update, or nobody: a write without a client id must not be
            # attributed to the previous writer
            self._client_id = client_id
            value = self._value

        logger.info(f"{client_id}: New eTag value: {value}, set by {client_id}")
        self.tag_condition.notify_all()
        return value


@dataclass
class Change:
    """One write: the eTag it produced, who made it, and the full paths and values it set."""
    etag: int
    client_id: Optional[int]
    values: dict[str, Any]


class Datastore:
    """
    Virtual implementation of the MOTU AVB datastore.

    Like the device, it is a flat map of paths to values. A path can be both a value and the parent of other
    paths (the device has some).
    """
    def __init__(
        self,
        initial_state: Optional[Union[str, DatastoreDict]]=None,
        model: Optional[Model]=None,
    ) -> None:
        """
        Initialises the Datastore, loading state from a json file or dictionary, if provided. The state
        can be flat ({"mix/chan/0/name": ...}) or nested ({"mix": {"chan": ...}}).
        """
        self.etag = ETag()
        self.datastoreLock = Lock()
        self.model = model
        self.changes: deque[Change] = deque(maxlen=HISTORY_LIMIT)
        self._floor = 0  # eTags below this predate a replace(): clients holding one get everything again

        # Count the writes, and the times the set of paths changed, so that what is worked out from the values can be kept until then.
        self.revision = 0
        self.layout_revision = 0

        self._data: dict[str, Any] = {}

        if initial_state:
            if isinstance(initial_state, str):
                with open(initial_state) as f:
                    self._data = self._flatten_tree(json.load(f))

                logger.info(f"Loaded datastore state from file {initial_state}")
            elif isinstance(initial_state, dict):
                self._data = self._flatten_tree(initial_state)
                logger.info("Loaded datastore state from dictionary")
            else:
                logger.info(f"Unable to load datastore state from provided state: {initial_state}")

    def _flatten_tree(self, tree, basePath: str="") -> DatastoreDict:
        """
        Flattens a dictionary into a dictionary of single paths.

        e.g.

        { "mix": { "chan": { "0": { "name": "Channel Name" }}}}

        becomes:

        { "mix/chan/0/name": "Channel Name"}

        A dictionary that is already flat is returned as it is.
        """
        res: DatastoreDict = {}

        for k, v in tree.items():
            currentPath = f"{basePath}/{k}" if basePath != "" else k

            if isinstance(v, dict):
                res.update(self._flatten_tree(v, currentPath))
            else:
                res[currentPath] = v

        return res

    def parse_value(self, value: Any) -> Union[str, int, float]:
        """
        Parses a value as integer, float or string. Numbers are kept as they are, so a JSON 0.5 stays 0.5;
        text is read as a number when it is one.
        """
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, (int, float)):
            return value
        try:
            return int(value)
        except ValueError:
            try:
                return float(value)
            except ValueError:
                return value

    def _expand_updates(self, base_path: str, values: dict) -> dict[str, Any]:
        """
        The full paths a write sets: keys are relative to base_path, the key "value" means base_path itself,
        and a nested object stands for the paths under its key.
        """
        res: dict[str, Any] = {}
        for k, v in values.items():
            path = "/".join(part for part in [base_path.strip("/"), "" if k == "value" else k.strip("/")] if part)
            if isinstance(v, dict):
                res.update(self._flatten_tree(v, path))
            else:
                res[path] = self.parse_value(v)
        return res

    @staticmethod
    def _under(path: str, values: dict[str, Any]) -> dict[str, Any]:
        """The part of a flat map at or under path, with keys relative to it ("value" for the path itself)."""
        if path == "":
            return dict(values)
        prefix = path + "/"
        res = {k[len(prefix):]: v for k, v in values.items() if k.startswith(prefix)}
        if path in values:
            res["value"] = values[path]
        return res

    def read(self, path: str="") -> DatastoreDict:
        """
        Read datastore values at the given path. If none given, read all values. A path with others
        under it gives their paths relative to it; a single value is {"value": ...}.
        """
        return self._under(path.strip("/"), self._data)

    def value(self, path: str, default: Any = None) -> Any:
        """The value at exactly this path, without copying anything: for code that reads a few keys often."""
        return self._data.get(path, default)

    def keys(self):
        return self._data.keys()

    def read_since(self, etag: int, client_id: Optional[int]=None, path: str="") -> Optional[DatastoreDict]:
        """
        Everything under path that changed after the given eTag, apart from changes made by client_id, the
        latest value of each. None if the history no longer reaches back that far.
        """
        if etag < self._floor or (self.changes and self.changes[0].etag > etag + 1):
            return None
        merged: dict[str, Any] = {}
        for change in self.changes:
            if change.etag > etag and (client_id is None or change.client_id != client_id):
                merged.update(change.values)
        return self._under(path.strip("/"), merged)

    async def wait_for_updates(self, timeout:Union[int, datetime.timedelta]=15) -> bool:
        """
        Wait for updates to the eTag.
        """
        if isinstance(timeout, int):
            timeout = datetime.timedelta(seconds=timeout)

        return await self.etag.tag_condition.wait(timeout=timeout)

    async def write(
        self,
        base_path: str,
        values: dict[str, Union[str, float, int]],
        client_id: Optional[int]=None
    ) -> None:
        """
        Write the values under the given base path. Raises WriteRejected if the device model refuses them.
        """
        async with self.datastoreLock:
            updates = self._expand_updates(base_path, values)
            if self.model is not None:
                updates = self.model.process(self._data, updates)
            paths = len(self._data)
            self._data.update(updates)
            self.revision += 1
            if len(self._data) != paths:  # paths are only ever added, except by replace()
                self.layout_revision += 1
            etag = await self.etag.increment(client_id)
            self.changes.append(Change(etag, client_id, updates))

    async def replace(self, state: DatastoreDict, model: Optional[Model]=None) -> None:
        """
        Swap the whole state (and the device model with it), as loading another interface would. Long-polling
        clients are woken and, as their history is gone, sent everything.
        """
        async with self.datastoreLock:
            self._data = self._flatten_tree(state)
            self.revision += 1
            self.layout_revision += 1
            self.model = model
            self.changes.clear()
            self._floor = await self.etag.increment(None)
