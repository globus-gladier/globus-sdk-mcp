"""Builders for Transfer methods that take rich SDK objects instead of plain arguments."""

from typing import Any

import globus_sdk
from globus_sdk.services.transfer import CreateTunnelData

_MISSING = globus_sdk.MISSING


def _opt(value: Any) -> Any:
    return _MISSING if value is None else value


def transfer_data(
    source_endpoint: str,
    destination_endpoint: str,
    DATA: list[dict[str, Any]],
    label: str | None = None,
    sync_level: int | None = None,
    verify_checksum: bool | None = None,
    preserve_timestamp: bool | None = None,
    encrypt_data: bool | None = None,
    delete_destination_extra: bool | None = None,
    skip_source_errors: bool | None = None,
    fail_on_quota_errors: bool | None = None,
    filter_rules: list[dict[str, Any]] | None = None,
    deadline: str | None = None,
    notify_on_succeeded: bool | None = None,
    notify_on_failed: bool | None = None,
    store_base_path_info: bool | None = None,
    source_local_user: str | None = None,
    destination_local_user: str | None = None,
) -> dict[str, Any]:
    """A transfer document from the Transfer action provider's input (see tools.yaml).
    `DATA` is upper case because that is the field's name in the Transfer API."""
    additional: dict[str, Any] = {}
    if filter_rules:
        additional["filter_rules"] = [{"DATA_TYPE": "filter_rule", **r} for r in filter_rules]
    if store_base_path_info is not None:
        additional["store_base_path_info"] = store_base_path_info
    data = globus_sdk.TransferData(
        source_endpoint=source_endpoint,
        destination_endpoint=destination_endpoint,
        label=_opt(label),
        sync_level=_opt(sync_level),
        verify_checksum=_opt(verify_checksum),
        preserve_timestamp=_opt(preserve_timestamp),
        encrypt_data=_opt(encrypt_data),
        delete_destination_extra=_opt(delete_destination_extra),
        skip_source_errors=_opt(skip_source_errors),
        fail_on_quota_errors=_opt(fail_on_quota_errors),
        deadline=_opt(deadline),
        notify_on_succeeded=_opt(notify_on_succeeded),
        notify_on_failed=_opt(notify_on_failed),
        source_local_user=_opt(source_local_user),
        destination_local_user=_opt(destination_local_user),
        additional_fields=additional or None,
    )
    for item in DATA:
        data.add_item(
            source_path=item["source_path"],
            destination_path=item["destination_path"],
            recursive=_opt(item.get("recursive")),
            external_checksum=_opt(item.get("external_checksum")),
            checksum_algorithm=_opt(item.get("checksum_algorithm")),
        )
    return {"data": data}


def delete_data(
    endpoint: str,
    DATA: list[dict[str, Any]],
    label: str | None = None,
    recursive: bool | None = None,
    ignore_missing: bool | None = None,
    interpret_globs: bool | None = None,
    deadline: str | None = None,
    notify_on_succeeded: bool | None = None,
    notify_on_failed: bool | None = None,
    store_base_path_info: bool | None = None,
    local_user: str | None = None,
) -> dict[str, Any]:
    """A delete document from the Delete action provider's input (see tools.yaml)."""
    data = globus_sdk.DeleteData(
        endpoint=endpoint,
        label=_opt(label),
        recursive=_opt(recursive),
        ignore_missing=_opt(ignore_missing),
        interpret_globs=_opt(interpret_globs),
        deadline=_opt(deadline),
        notify_on_succeeded=_opt(notify_on_succeeded),
        notify_on_failed=_opt(notify_on_failed),
        local_user=_opt(local_user),
        additional_fields=(
            {"store_base_path_info": store_base_path_info}
            if store_base_path_info is not None
            else None
        ),
    )
    for item in DATA:
        data.add_item(item["path"])
    return {"data": data}


def task_events(
    task_id: str,
    limit: int | None = None,
    offset: int | None = None,
    errors_only: bool | None = None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"task_id": task_id, "limit": _opt(limit), "offset": _opt(offset)}
    if errors_only:
        kwargs["query_params"] = {"filter": "is_error:1"}
    return kwargs


def _fields(**values: Any) -> dict[str, Any]:
    """The given fields that are set."""
    return {k: v for k, v in values.items() if v is not None}


def bookmark(collection_id: str, path: str, name: str) -> dict[str, Any]:
    return {"bookmark_data": {"endpoint_id": collection_id, "path": path, "name": name}}


def bookmark_update(bookmark_id: str, name: str) -> dict[str, Any]:
    return {"bookmark_id": bookmark_id, "bookmark_data": {"name": name}}


def task_update(
    task_id: str, label: str | None = None, deadline: str | None = None
) -> dict[str, Any]:
    return {"task_id": task_id, "data": _fields(label=label, deadline=deadline)}


def shared_endpoint(
    host_endpoint: str,
    host_path: str,
    display_name: str,
    description: str | None = None,
) -> dict[str, Any]:
    """A guest collection document. `host_endpoint` is the collection that holds `host_path`."""
    return {
        "data": {
            "DATA_TYPE": "shared_endpoint",
            "host_endpoint": host_endpoint,
            "host_path": host_path,
            "display_name": display_name,
            **_fields(description=description),
        }
    }


def acl_rule(
    endpoint_id: str,
    path: str,
    principal_type: str,
    permissions: str,
    principal: str | None = None,
    notify_email: str | None = None,
    notify_message: str | None = None,
) -> dict[str, Any]:
    return {
        "endpoint_id": endpoint_id,
        "rule_data": {
            "DATA_TYPE": "access",
            "path": path,
            "principal_type": principal_type,
            "principal": principal or "",
            "permissions": permissions,
            **_fields(notify_email=notify_email, notify_message=notify_message),
        },
    }


def acl_rule_update(endpoint_id: str, rule_id: str, permissions: str) -> dict[str, Any]:
    return {
        "endpoint_id": endpoint_id,
        "rule_id": rule_id,
        "rule_data": {"DATA_TYPE": "access", "permissions": permissions},
    }


def role(endpoint_id: str, principal_type: str, principal: str, role: str) -> dict[str, Any]:
    return {
        "endpoint_id": endpoint_id,
        "role_data": {
            "DATA_TYPE": "role",
            "principal_type": principal_type,
            "principal": principal,
            "role": role,
        },
    }


def tunnel(
    initiator_stream_access_point: str,
    listener_stream_access_point: str,
    label: str | None = None,
    lifetime_mins: int | None = None,
    restartable: bool | None = None,
) -> dict[str, Any]:
    return {
        "data": CreateTunnelData(
            initiator_stream_access_point,
            listener_stream_access_point,
            label=_opt(label),
            lifetime_mins=_opt(lifetime_mins),
            restartable=_opt(restartable),
        )
    }


def tunnel_stop(tunnel_id: str) -> dict[str, Any]:
    """Tunnels are stopped, not paused: the Transfer API's only update is state STOPPING."""
    return {
        "tunnel_id": tunnel_id,
        "update_doc": {"data": {"type": "Tunnel", "attributes": {"state": "STOPPING"}}},
    }
