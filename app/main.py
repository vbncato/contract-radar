"""HTTP glue: parse the three inputs, run compare() and assess(), return JSON."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from app.compare import compare
from app.impact import assess
from app.models import CompareRequest, CompareResult, InputErrorItem, Manifest
from app.openapi import MAX_DOCUMENT_BYTES, InputError, load_contract, parse_json

ROOT = Path(__file__).resolve().parent
WEB_DIR = ROOT / "web"
EXAMPLES_DIR = ROOT.parent / "examples"
EXAMPLE_FILES = {"old_contract": "before.json", "new_contract": "after.json", "dependencies": "workflows.json"}
MAX_REQUEST_BYTES = 3 * MAX_DOCUMENT_BYTES * 2 + 64 * 1024  # three documents, JSON-escaped

app = FastAPI(title="Contract Radar", version="0.1.0")
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


def _errors(status: int, items: list[InputErrorItem]) -> JSONResponse:
    return JSONResponse(status_code=status, content={"errors": [i.model_dump() for i in items]})


@app.middleware("http")
async def limit_body_size(request: Request, call_next):
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > MAX_REQUEST_BYTES:
        return _errors(413, [InputErrorItem(
            input="request", message=f"Request is larger than {MAX_REQUEST_BYTES:,} bytes.")])
    return await call_next(request)


@app.exception_handler(RequestValidationError)
async def request_shape_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    items = []
    for err in exc.errors():
        loc = [str(p) for p in err.get("loc", []) if p != "body"]
        name = loc[0] if loc and loc[0] in EXAMPLE_FILES else "request"
        items.append(InputErrorItem(input=name, message=err.get("msg", "Invalid request"), location=".".join(loc) or None))
    return _errors(422, items)


def _load_manifest(text: str) -> Manifest:
    data = parse_json(text, "dependencies")
    try:
        return Manifest.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        location = ".".join(str(p) for p in first["loc"]) or None
        message = first["msg"].removeprefix("Value error, ")
        raise InputError("dependencies", message, location) from None


@app.post("/api/compare", response_model=CompareResult)
def compare_endpoint(body: CompareRequest):
    errors: list[InputErrorItem] = []
    parsed = {}
    loaders = {"old_contract": load_contract, "new_contract": load_contract,
               "dependencies": lambda text, _name: _load_manifest(text)}
    for name, loader in loaders.items():
        try:
            parsed[name] = loader(getattr(body, name), name)
        except InputError as exc:
            errors.append(InputErrorItem(input=exc.input_name, message=exc.message, location=exc.location))
    if errors:
        return _errors(422, errors)

    old, new, manifest = parsed["old_contract"], parsed["new_contract"], parsed["dependencies"]
    changes = compare(old, new)
    changes, workflows, summary = assess(changes, old, new, manifest)
    return CompareResult(summary=summary, changes=changes, workflows=workflows)


@app.get("/api/examples/{name}")
def example(name: str) -> dict[str, str]:
    folder = EXAMPLES_DIR / name
    if not name.replace("-", "").isalnum() or not folder.is_dir():
        raise HTTPException(status_code=404, detail="Unknown example")
    return {key: (folder / file).read_text(encoding="utf-8") for key, file in EXAMPLE_FILES.items()}


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")
