"""Compute tasks carry their arguments and results in Compute's own serialization.

Arguments are sent as JSON, so what runs is decided by the function that was registered and by
plain data, not by anything this server pickles. Results are asked back as JSON too, so that
whatever reads them later never has to open a pickled one, which can run code.
"""

from typing import Any

from globus_compute_sdk.sdk.batch import Batch
from globus_compute_sdk.serialize import ComputeSerializer
from globus_compute_sdk.serialize.concretes import JSONData

JSON_STRATEGY = "globus_compute_sdk.serialize.concretes.JSONData"

_JSON = JSONData()  # type: ignore[no-untyped-call]

_WRITER = ComputeSerializer(strategy_data=_JSON)


def submit_data(
    endpoint_id: str,
    function_id: str,
    args: list[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    user_endpoint_config: dict[str, Any] | None = None,
    resource_specification: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The arguments for ComputeClientV3.submit: one task, with JSON arguments, asking for a
    JSON result."""
    batch = Batch(
        task_group_id=None,
        resource_specification=resource_specification,
        user_endpoint_config=user_endpoint_config,
        serializer=_WRITER,
        result_serializers=[JSON_STRATEGY],
    )
    batch.add(function_id, args=tuple(args or ()), kwargs=kwargs or {})
    return {"endpoint_id": endpoint_id, "data": batch.prepare()}
