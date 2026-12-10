import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.validator import ValidationError, parse_body, validate_schema, validate_context

logger = logging.getLogger(__name__)

app = FastAPI()

import importlib.util
from app import sequencer

if importlib.util.find_spec("app.processor") is not None:
    from app.processor import process as _process
else:
    from app.models import stub_process as _process

sequencer.set_processor(_process)


@app.get("/")
async def root():
    return {"service": "night-watch", "status": "ok"}


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    try:
        raw = await request.body()
        obj = parse_body(raw)
        validate_schema(obj)

        session = sequencer.get_session(obj["session_id"])
        if obj["type"] == "SESSION_START" and session is None:
            session = sequencer.create_session(obj)

        validate_context(obj, session)
        status, body = await sequencer.submit(session, obj)
    except ValidationError as e:
        status, body = e.status, {"error": e.code}
    except Exception:
        logger.exception("unhandled error")
        status, body = 500, {"error": "INTERNAL_ERROR"}

    return JSONResponse(content=body, status_code=status)


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception):
    logger.exception("unhandled error")
    return JSONResponse(status_code=500, content={"error": "INTERNAL_ERROR"})
