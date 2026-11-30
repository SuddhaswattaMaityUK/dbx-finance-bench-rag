"""Waiting for the agents' serving endpoints: used by deploy_agents and score_agents.

agents.deploy only starts a deployment: building an endpoint's container takes several minutes, and a request
before it is ready fails with "The given endpoint is not ready to serve traffic yet". An endpoint scaled to zero
(scale_to_zero=True) is ready but asleep: its first request wakes it, which can also take minutes.

The endpoint's state is read from the REST API, which works with any version of the Databricks SDK.
"""

import time

CHECK_SECONDS = 30


def wait_until_ready(w, endpoint: str, timeout_minutes: int = 60) -> None:
    """Return once the endpoint is READY with no update in progress. A failed update fails here, with its state."""
    deadline = time.time() + timeout_minutes * 60
    while True:
        state = w.api_client.do("GET", f"/api/2.0/serving-endpoints/{endpoint}")["state"]
        if state.get("ready") == "READY" and state.get("config_update") == "NOT_UPDATING":
            return
        assert state.get("config_update") != "UPDATE_FAILED", f"{endpoint}: the deployment failed: {state}"
        assert time.time() < deadline, f"{endpoint} is not ready after {timeout_minutes} minutes: {state}"
        print(time.strftime("%H:%M"), endpoint, state.get("ready"), state.get("config_update"))
        time.sleep(CHECK_SECONDS)


def wake_up(w, endpoint: str, request: dict, timeout_minutes: int = 20) -> None:
    """Send one request until the endpoint answers: an endpoint scaled to zero fails while it is waking up.

    The errors caught here are expected while it wakes; any other problem shows when the time is up.
    """
    deadline = time.time() + timeout_minutes * 60
    while True:
        try:
            w.api_client.do("POST", f"/serving-endpoints/{endpoint}/invocations", body=request)
            return
        except Exception as error:  # noqa: BLE001 - waking up: retried until the deadline, then raised
            if time.time() >= deadline:
                raise
            print(time.strftime("%H:%M"), endpoint, "waking up:", str(error)[:120])
            time.sleep(CHECK_SECONDS)
