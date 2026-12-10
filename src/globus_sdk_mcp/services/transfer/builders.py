"""Builders for Transfer methods that take rich SDK objects instead of plain arguments."""

from typing import Any

import globus_sdk

_MISSING = globus_sdk.MISSING


def _opt(value: Any) -> Any:
    return _MISSING if value is None else value


def transfer_data(
    source_collection_id: str,
    destination_collection_id: str,
    source_path: str,
    destination_path: str,
    label: str | None = None,
    recursive: bool | None = None,
    sync_level: str | None = None,
    verify_checksum: bool | None = None,
    preserve_timestamp: bool | None = None,
    encrypt_data: bool | None = None,
    delete_destination_extra: bool | None = None,
) -> dict[str, Any]:
    data = globus_sdk.TransferData(
        source_endpoint=source_collection_id,
        destination_endpoint=destination_collection_id,
        label=_opt(label),
        sync_level=_opt(sync_level),
        verify_checksum=_opt(verify_checksum),
        preserve_timestamp=_opt(preserve_timestamp),
        encrypt_data=_opt(encrypt_data),
        delete_destination_extra=_opt(delete_destination_extra),
    )
    data.add_item(
        source_path=source_path, destination_path=destination_path, recursive=_opt(recursive)
    )
    return {"data": data}


def delete_data(
    endpoint_id: str,
    path: str,
    label: str | None = None,
    recursive: bool | None = None,
    ignore_missing: bool | None = None,
) -> dict[str, Any]:
    data = globus_sdk.DeleteData(
        endpoint=endpoint_id,
        label=_opt(label),
        recursive=_opt(recursive),
        ignore_missing=_opt(ignore_missing),
    )
    data.add_item(path)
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
