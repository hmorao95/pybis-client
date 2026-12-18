"""This module reads SDMX-JSON structure messages: dimensions, codes and availability (no HTTP)."""

from __future__ import annotations  # For postponed evaluation of annotations

import json  # For decoding structure messages
import re  # For splitting SDMX URNs
from collections.abc import Mapping  # For the JSON item type
from typing import Any, NamedTuple  # For JSON values and the structure tuples

import pandas as pd  # For the dataflow list frame

from pybis.exceptions import BISError  # For the malformed-message error
from pybis.keys import _AGENCY, _Flow  # For the default agency and the flow type

# An SDMX URN: ``...=AGENCY:ID(VERSION)``, then ``.ITEM`` for a concept.
_URN = re.compile(r"=([^:=]+):([^(]+)\(([^)]*)\)(?:\.(.+))?$")


# --------------------------------------------------------------------------- #
# Structure messages (SDMX-JSON)
# --------------------------------------------------------------------------- #
class _Component(NamedTuple):
    """This class is a dimension or attribute of a data structure."""

    id: str
    position: int | None
    codelist: tuple[str, str, str] | None  # (agency, id, version)
    concept: tuple[str, str]  # (scheme id, concept id)


class Availability(NamedTuple):
    """
    This class records what a dataflow (or a key of it) holds, from an "actual" content constraint.

    Attributes:
        flow (str): The dataflow, ``BIS,ID``.
        series (int | None): The number of series (``None`` when the BIS
            does not say).
        codes (dict[str, tuple[str, ...]]): Each dimension's codes that have
            data.
    """

    flow: str
    series: int | None
    codes: dict[str, tuple[str, ...]]


class _Structure(NamedTuple):
    """This class holds the parts of a dataflow's structure message this package uses."""

    flow: _Flow
    name: str
    dimensions: tuple[_Component, ...]
    attributes: tuple[_Component, ...]
    concepts: dict[tuple[str, str], str]
    codelists: dict[tuple[str, str, str], dict[str, str]]


def _json(text: str) -> dict[str, Any]:
    """
    This function parses a structure message and returns its ``data`` part.

    Args:
        text (str): The SDMX-JSON document.

    Returns:
        dict[str, Any]: The message's ``data`` object (empty if missing).

    Raises:
        BISError: If the text is not an SDMX-JSON message.
    """
    try:
        message = json.loads(text)
    except ValueError as exc:
        msg = f"Unexpected answer from the BIS (not JSON): {text[:200]!r}"
        raise BISError(msg) from exc
    if not isinstance(message, dict):
        msg = (
            f"Unexpected answer from the BIS (not an SDMX-JSON message): {text[:200]!r}"
        )
        raise BISError(msg)
    data = message.get("data")
    return data if isinstance(data, dict) else {}


def _urn(urn: object) -> tuple[str, str, str, str]:
    """
    This function splits an SDMX URN.

    Args:
        urn (object): Such as ``urn:...Codelist=BIS:CL_FREQ(1.0)`` or
            ``urn:...Concept=BIS:STANDALONE_CONCEPT_SCHEME(1.0).FREQ``.

    Returns:
        tuple[str, str, str, str]: Agency, id, version and item (``""`` where
        absent; all empty for anything that is not a URN).
    """
    m = _URN.search(str(urn or ""))
    if not m:
        return "", "", "", ""
    return m[1], m[2], m[3], m[4] or ""


def _name(item: Mapping[str, Any]) -> str:
    """
    This function returns an item's English name (or its name, or its id).

    Args:
        item (Mapping[str, Any]): A dataflow, concept, codelist or code.

    Returns:
        str: The name.
    """
    names = item.get("names")
    if isinstance(names, Mapping) and names.get("en"):
        return str(names["en"]).strip()
    if item.get("name"):
        return str(item["name"]).strip()
    return str(item.get("id", ""))


def _parse_dataflows(text: str) -> pd.DataFrame:
    """
    This function reads the dataflow list.

    Args:
        text (str): A ``dataflow/BIS/all/latest`` structure message (stubs
            suffice).

    Returns:
        pd.DataFrame: Columns ``[agency, flow, version, name]``, sorted by
        agency and flow.
    """
    rows = [
        {
            "agency": str(flow.get("agencyID", "")),
            "flow": str(flow.get("id", "")),
            "version": str(flow.get("version", "")),
            "name": _name(flow),
        }
        for flow in _json(text).get("dataflows", [])
    ]
    frame = pd.DataFrame(rows, columns=["agency", "flow", "version", "name"])
    return frame.sort_values(["agency", "flow"]).reset_index(drop=True)


def _component(item: Mapping[str, Any]) -> _Component:
    """
    This function reads a dimension or attribute definition.

    Args:
        item (Mapping[str, Any]): A dimension or attribute object.

    Returns:
        _Component: Its id, key position, code list and concept.
    """
    cid = str(item.get("id", ""))
    representation = item.get("localRepresentation") or {}
    agency, list_id, version, _ = _urn(representation.get("enumeration"))
    _, scheme, _, concept = _urn(item.get("conceptIdentity"))
    position = item.get("position")
    return _Component(
        cid,
        int(position) if position is not None else None,
        (agency, list_id, version) if list_id else None,
        (scheme, concept or cid),
    )


def _availability(constraint: Mapping[str, Any]) -> Availability:
    """
    This function reads an "actual" content constraint.

    Args:
        constraint (Mapping[str, Any]): A content constraint of type actual.

    Returns:
        Availability: The series count and the codes with data.
    """
    attached = (constraint.get("constraintAttachment") or {}).get("dataflows") or [""]
    agency, flow_id, _, _ = _urn(attached[0])
    count = None
    for note in constraint.get("annotations", []):
        if note.get("id") == "series_count":
            title = str(note.get("title", "")).strip()
            count = int(title) if title.isdigit() else None
    codes: dict[str, tuple[str, ...]] = {}
    for region in constraint.get("cubeRegions", [])[:1]:
        for kv in region.get("keyValues", []):
            values = tuple(
                str(v.get("value", "") if isinstance(v, Mapping) else v).strip()
                for v in kv.get("values", [])
            )
            if values:
                codes[str(kv.get("id", ""))] = values
    return Availability(
        flow=f"{agency},{flow_id}" if flow_id else "",
        series=count,
        codes=codes,
    )


def _actual_constraint(data: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """
    This function picks the "actual" content constraint of a structure message.

    Args:
        data (Mapping[str, Any]): A structure message's ``data`` object.

    Returns:
        Mapping[str, Any] | None: The first constraint of type (or role)
        actual, or ``None`` if there is none.
    """
    for key in ("contentConstraints", "dataConstraints"):
        for c in data.get(key, []):
            if str(c.get("type", c.get("role", ""))).lower() == "actual":
                found: Mapping[str, Any] = c
                return found
    return None


def _concepts(data: Mapping[str, Any]) -> dict[tuple[str, str], str]:
    """
    This function reads the concept names of a structure message.

    Args:
        data (Mapping[str, Any]): The message's ``data`` object.

    Returns:
        dict[tuple[str, str], str]: (scheme id, concept id) to its name.
    """
    return {
        (str(scheme.get("id", "")), str(c.get("id", ""))): _name(c)
        for scheme in data.get("conceptSchemes", [])
        for c in scheme.get("concepts", [])
    }


def _codelists(data: Mapping[str, Any]) -> dict[tuple[str, str, str], dict[str, str]]:
    """
    This function reads the code lists of a structure message.

    Args:
        data (Mapping[str, Any]): The message's ``data`` object.

    Returns:
        dict[tuple[str, str, str], dict[str, str]]: (agency, id, version) to
        each code's name.
    """
    return {
        (
            str(cl.get("agencyID", "")),
            str(cl.get("id", "")),
            str(cl.get("version", "")),
        ): {str(c.get("id", "")): _name(c) for c in cl.get("codes", [])}
        for cl in data.get("codelists", [])
    }


def _parse_structure(text: str, flow: _Flow) -> _Structure:
    """
    This function reads a dataflow's structure message (with ``references=descendants``).

    Code lists are keyed by agency, id and version, because one message can
    hold two versions of a list.

    Args:
        text (str): The structure message.
        flow (_Flow): The dataflow asked for.

    Returns:
        _Structure: The dataflow, dimensions in key order, attributes, concept
        names and code lists.

    Raises:
        BISError: If the message has no such dataflow or no data structure.
    """
    data = _json(text)
    flows = [
        d
        for d in data.get("dataflows", [])
        if d.get("id") == flow.id and d.get("agencyID", _AGENCY) == flow.agency
    ]
    if not flows:
        msg = f"The BIS sent no dataflow {flow.text()}."
        raise BISError(msg)
    dataflow = flows[0]
    _, dsd_id, dsd_version, _ = _urn(dataflow.get("structure"))
    dsds = data.get("dataStructures", [])
    wanted = [
        d for d in dsds if (d.get("id"), d.get("version")) == (dsd_id, dsd_version)
    ]
    candidates = wanted or dsds
    if not candidates:
        msg = f"The BIS sent no data structure for {flow.text()}."
        raise BISError(msg)
    parts = candidates[0].get("dataStructureComponents", {})
    dims = (parts.get("dimensionList") or {}).get("dimensions", [])
    attrs = (parts.get("attributeList") or {}).get("attributes", [])
    return _Structure(
        flow=_Flow(str(dataflow.get("agencyID", flow.agency)), flow.id, flow.version),
        name=_name(dataflow),
        dimensions=tuple(sorted(map(_component, dims), key=lambda d: d.position or 0)),
        attributes=tuple(map(_component, attrs)),
        concepts=_concepts(data),
        codelists=_codelists(data),
    )


def _concept_name(spec: _Structure, component: _Component) -> str:
    """
    This function returns a component's concept name.

    Args:
        spec (_Structure): The structure.
        component (_Component): A dimension or attribute.

    Returns:
        str: The name, or the id when the concept is not in the message.
    """
    if name := spec.concepts.get(component.concept):
        return name
    by_id = [n for (_, cid), n in spec.concepts.items() if cid == component.concept[1]]
    return by_id[0] if by_id else component.id


def _find_component(spec: _Structure, name: str) -> _Component:
    """
    This function finds a dimension or attribute by id, ignoring case.

    Args:
        spec (_Structure): The structure.
        name (str): The id.

    Returns:
        _Component: The component.

    Raises:
        ValueError: If there is none.
    """
    wanted = name.strip().upper()
    found = {c.id.upper(): c for c in (*spec.attributes, *spec.dimensions)}.get(wanted)
    if found is None:
        dims = ", ".join(d.id for d in spec.dimensions)
        msg = f"{spec.flow.id} has no dimension {name!r}; its dimensions are {dims}."
        raise ValueError(msg)
    return found


def _check_codes(spec: _Structure, key: str) -> None:
    """
    This function checks every code of a key against its dimension's code list.

    Args:
        spec (_Structure): The structure.
        key (str): The key, one part per dimension.

    Raises:
        ValueError: If a code is not in its dimension's code list (with a
            hint when only its case differs).
    """
    for dim, part in zip(spec.dimensions, key.split("."), strict=True):
        listing = spec.codelists.get(dim.codelist) if dim.codelist else None
        if not listing:
            continue
        for code in filter(None, part.split("+")):
            if code in listing:
                continue
            close = [c for c in listing if c.lower() == code.lower()]
            hint = f" Did you mean {close[0]!r}?" if close else ""
            msg = (
                f"{code!r} is not a code of {spec.flow.id}'s {dim.id}.{hint} "
                f"See codes({spec.flow.id!r}, {dim.id!r})."
            )
            raise ValueError(msg)
