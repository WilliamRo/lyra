"""Turn-local memory and skill catalog sync. Only IDs, versions and revisions are durable."""

from dataclasses import dataclass
from typing import Optional
import asyncio


def _number(value):
    return type(value) is int and 0 <= value < 2**63


MAX_KNOWN_ENTRIES = 16384
MAX_KNOWN_SKILLS = 2048
_UNSET = object()


def _is_bad_known(exc):
    return getattr(exc, "status", None) == 422 and getattr(exc, "code", None) == "bad_known"


def _id_map(values, minimum):
    return isinstance(values, dict) and all(
        isinstance(k, str) and 0 < len(k) <= 19 and k.isascii() and k.isdecimal()
        and k[0] != "0" and int(k) < 2**63 and _number(v) and v >= minimum
        for k, v in values.items()
    )


def valid_skills(known_skills, skill_revisions):
    return (
        _id_map(known_skills, 1)
        and isinstance(skill_revisions, dict)
        and _number(skill_revisions.get("org"))
        and "projects" in skill_revisions
        and _id_map(skill_revisions.get("projects"), 0)
        and all(isinstance(k, str) and _number(v) for k, v in skill_revisions.items() if k != "projects")
    )


def valid(known, revisions, known_skills=_UNSET, skill_revisions=_UNSET):
    # Snapshots from pre-delta servers track only org. Switching back to a
    # delta server must bootstrap again, even if there are no member projects.
    base = (
        _id_map(known, 1) and isinstance(revisions, dict) and _number(revisions.get("org"))
        and (not known or "projects" in revisions)
        and _id_map(revisions.get("projects", {}), 0)
        and all(isinstance(k, str) and _number(v) for k, v in revisions.items() if k != "projects")
    )
    if known_skills is _UNSET and skill_revisions is _UNSET:
        return base
    return (
        base
        and "projects" in revisions
        and valid_skills(known_skills, skill_revisions)
        and set(skill_revisions["projects"]) == set(revisions["projects"])
    )


def _revision_vector(sync):
    current = {
        k: v.get("revision")
        for k, v in sync.items()
        if k != "projects" and isinstance(v, dict)
    }
    projects = sync.get("projects")
    if isinstance(projects, dict):
        current["projects"] = {
            k: v.get("revision")
            for k, v in projects.items()
            if isinstance(v, dict)
        }
    return current


def due(synced, delta_on, sync, org, *, skills_on=False, synced_skills=None, skill_sync=None):
    if not synced or delta_on != ("projects" in synced):
        return True
    if isinstance(org, dict) and (org.get("revision") != synced["org"]
                                  or org.get("read_revision") != org.get("revision")):
        return True
    if not delta_on:
        return False
    if isinstance(sync, dict) and _revision_vector(sync) != synced:
        return True
    active_skills = bool(skills_on)
    if active_skills != bool(synced_skills):
        return True
    if not active_skills or not isinstance(skill_sync, dict):
        return False
    s_org = skill_sync.get("org")
    if isinstance(s_org, dict) and (s_org.get("revision") != synced_skills.get("org")
                                    or s_org.get("read_revision") != s_org.get("revision")):
        return True
    s_projects = skill_sync.get("projects")
    if isinstance(s_projects, dict) and any(
        isinstance(v, dict) and v.get("read_revision") != v.get("revision")
        for v in s_projects.values()
    ):
        return True
    return _revision_vector(skill_sync) != synced_skills


@dataclass
class Update:
    text: str
    known: dict
    revisions: dict
    dispatched: bool = False
    receipt: Optional[asyncio.Task] = None
    known_skills: Optional[dict] = None
    skill_revisions: Optional[dict] = None

    def acknowledge(self, client):
        skill_revs = self.skill_revisions
        for project_id, revision in self.revisions.get("projects", {}).items():
            if skill_revs is not None:
                client.memory_read_ack(
                    revision, scope="project", project_id=int(project_id),
                    skill_revision=skill_revs["projects"][project_id],
                )
            else:
                client.memory_read_ack(revision, scope="project", project_id=int(project_id))
        if skill_revs is not None:
            client.memory_read_ack(self.revisions["org"], skill_revision=skill_revs["org"])
        else:
            client.memory_read_ack(self.revisions["org"])


def _delta_reply(client, known, skills_on, known_skills):
    send_known = known if (isinstance(known, dict) and len(known) <= MAX_KNOWN_ENTRIES) else {}
    if not skills_on:
        try:
            return client.memory_delta(send_known)
        except Exception as exc:
            if send_known and _is_bad_known(exc):
                return client.memory_delta({})
            raise
    send_skills = known_skills if (isinstance(known_skills, dict) and len(known_skills) <= MAX_KNOWN_SKILLS) else {}
    try:
        return client.memory_delta(send_known, send_skills)
    except Exception as exc:
        if not _is_bad_known(exc) or (not send_skills and not send_known):
            raise
    if send_skills:
        try:
            return client.memory_delta(send_known, {})
        except Exception as exc:
            if not (send_known and _is_bad_known(exc)):
                raise
    return client.memory_delta({}, {})


def fetch(client, delta_on, known, *, skills_on=False, known_skills=None):
    if delta_on:
        reply = _delta_reply(client, known, skills_on, known_skills)
        versions, revisions = reply["known"], reply["revisions"]
        if not isinstance(revisions, dict) or "projects" not in revisions:
            raise ValueError("missing project revisions")
        if skills_on:
            skill_versions, skill_revs = reply["known_skills"], reply["skill_revisions"]
            if not valid(versions, revisions, skill_versions, skill_revs) or not isinstance(reply["text"], str):
                raise ValueError("malformed memory response")
            stored_known = versions if len(versions) <= MAX_KNOWN_ENTRIES else {}
            stored_skills = skill_versions if len(skill_versions) <= MAX_KNOWN_SKILLS else {}
            return Update(reply["text"], stored_known, revisions,
                          known_skills=stored_skills, skill_revisions=skill_revs)
        if not valid(versions, revisions) or not isinstance(reply["text"], str):
            raise ValueError("malformed memory response")
        stored_known = versions if len(versions) <= MAX_KNOWN_ENTRIES else {}
        return Update(reply["text"], stored_known, revisions)
    reply = client.memory_snapshot()
    versions, revisions = {}, {"org": reply["revision"]}
    if not valid(versions, revisions) or not isinstance(reply["text"], str):
        raise ValueError("malformed memory response")
    return Update(reply["text"], versions, revisions)
