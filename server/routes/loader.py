"""HTTP surface for the active loader driver.

The handlers are deliberately plain `def`, not `async def`: drivers make
blocking calls (urllib to the runtime's admin API, subprocess probes), and in
an async handler those would freeze the event loop - and every chat stream
with it - for as long as they run (reload's timeout is 600s). FastAPI runs
sync handlers in a threadpool, which is exactly the isolation wanted here.


These routes know HTTP and nothing else: every handler asks the registry for
the active driver and serializes its (status, payload) result. Which runtime
serves the local models - llama.cpp today, Ollama or vLLM when their drivers
land - is the driver's business, not the route's. The wire shape is unchanged
from the pre-driver implementation.
"""
from typing import Optional

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from ..loaders import get_driver, list_drivers

router = APIRouter(prefix="/loader", tags=["loader"])


def _respond(result):
    status, payload = result
    if status == 200:
        return payload
    return JSONResponse(payload, status_code=status)


@router.get("/capabilities")
def loader_capabilities():
    """What the active driver can do, plus the drivers registered - the
    dashboard renders controls from this instead of assuming llama.cpp."""
    driver = get_driver()
    return {
        "active": driver.type_id,
        "capabilities": driver.capabilities(),
        "drivers": [{"type_id": d.type_id, "display_name": d.display_name}
                    for d in list_drivers()],
    }


@router.get("/status")
def loader_status():
    """Router + per-backend status; starts the loader when it's down."""
    return _respond(get_driver().status())


@router.get("/gpus")
def loader_gpus():
    """GPU inventory (via the runtime when up, direct probe otherwise)."""
    return _respond(get_driver().gpus())


@router.get("/config")
def loader_config():
    """Runtime config - readable even while the runtime is down."""
    return _respond(get_driver().get_config())


@router.put("/config")
def loader_save_config(body: dict):
    """Validate + save the runtime config."""
    return _respond(get_driver().save_config(body))


@router.post("/reload")
def loader_reload():
    """Restart all backends from the saved config (long: models reload)."""
    return _respond(get_driver().reload())


@router.get("/browse-ggufs")
def loader_browse_ggufs(root: Optional[str] = None):
    """List addable model files under the driver's models root."""
    return _respond(get_driver().discover_models(root))


@router.post("/backends/{bid:path}/start")
def loader_start_backend(bid: str):
    """Start one backend (health polling happens in the background)."""
    return _respond(get_driver().backend_action(bid, "start"))


@router.post("/backends/{bid:path}/stop")
def loader_stop_backend(bid: str):
    """Stop one backend; the loader's watchdog leaves it down."""
    return _respond(get_driver().backend_action(bid, "stop"))
