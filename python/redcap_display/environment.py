"""The installation's own smart variables, read from REDCap's API (standard library only).

``Engine(parsed, environment=...)`` needs the values that identify one REDCap installation (``user-name``, ``user-fullname``, ``user-email``,
``project-id``, ``project-title``, ``redcap-version``, ``event-id`` per event). They are not in a project export; REDCap's API has them. This asks for them
with the token of the user the pipeline runs as. ``post`` is injectable (a function ``(url, fields) -> parsed JSON``) so it can be tested without a server;
the default uses ``urllib``.
"""

import json
import urllib.parse
import urllib.request
import warnings
from typing import Any
from collections.abc import Callable, Mapping

Post = Callable[[str, Mapping[str, str]], Any]


def _post_json(url: str, fields: Mapping[str, str]) -> Any:
    body = urllib.parse.urlencode({**fields, "format": "json", "returnFormat": "json"}).encode("utf-8")
    with urllib.request.urlopen(urllib.request.Request(url, data=body, method="POST"), timeout=60) as response:  # noqa: S310
        text = response.read().decode("utf-8")
    try:
        return json.loads(text)
    except ValueError:
        return text.strip()   # the version call answers plain text


def environment_from_api(url: str, token: str, post: Post | None = None, username: str | None = None) -> dict[str, Any]:
    """``{"environment": {...}, "event_ids": {unique event name: id}}`` for the project the token belongs to.

    ``environment`` goes to ``Engine(parsed, environment=...)``; ``event_ids`` (REDCap's numeric id of each event, for ``[event-id]``) is returned
    separately because it differs per event: pass the one of the event being evaluated as ``environment["event-id"]`` in each call.
    """
    ask = post or _post_json
    project = ask(url, {"token": token, "content": "project"}) or {}
    users = ask(url, {"token": token, "content": "user"}) or []
    version = ask(url, {"token": token, "content": "version"})
    events: list[Mapping[str, Any]] = ask(url, {"token": token, "content": "event"}) or []
    environment: dict[str, str] = {}
    base = url.rstrip("/")
    if base.endswith("/api"):
        environment["redcap-base-url"] = base[: -len("api")]   # the API lives at <base url>api/; REDCap pipes the base url with its trailing slash
    if isinstance(project, Mapping):
        if project.get("project_id") is not None:
            environment["project-id"] = str(project["project_id"])
        if project.get("project_title") is not None:
            environment["project-title"] = str(project["project_title"])
    current = None
    if isinstance(users, list) and users:
        # REDCap's API does not say which user a token belongs to: name them with ``username``; otherwise, when the token sees one user, that one
        named = [user for user in users if user.get("username") == username] if username is not None else (users if len(users) == 1 else [])
        current = named[0] if named else None
    if username is not None and current is None:
        warnings.warn(f"username {username!r} was not found in the fetched user list; user values are unavailable", UserWarning, stacklevel=2)
    if isinstance(current, Mapping):
        environment["user-name"] = str(current.get("username", ""))
        environment["user-fullname"] = (str(current.get("firstname", "")) + " " + str(current.get("lastname", ""))).strip()
        environment["user-email"] = str(current.get("email", ""))
    if isinstance(version, str) and version and not version.strip().startswith("<"):
        environment["redcap-version"] = version.strip().strip('"')
    event_ids = {str(item.get("unique_event_name")): str(item.get("event_id")) for item in events if isinstance(item, Mapping) and item.get("event_id") is not None}
    return {"environment": environment, "event_ids": event_ids}
