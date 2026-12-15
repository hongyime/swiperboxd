"""Static web assets + extension download routes (split from auth router, T11)."""

from __future__ import annotations

import io
import json
import os
import zipfile
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

router = APIRouter()

_WEB_DIR = Path(__file__).parent.parent.parent / "web"


@router.get("/")
def root():
    return FileResponse(str(_WEB_DIR / "index.html"))

@router.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(str(_WEB_DIR / "logo.svg"), media_type="image/svg+xml")

def _extension_dir():
    return _WEB_DIR.parent.parent / "extension"

@router.get("/install")
def install_page():
    return FileResponse(str(_WEB_DIR / "install.html"))

@router.get("/downloads/swiperboxd-sync.zip")
def download_extension():
    extension_dir = _extension_dir()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(extension_dir.rglob("*")):
            if path.is_file() and path.name != ".DS_Store" and "__pycache__" not in path.parts:
                archive.write(path, path.relative_to(extension_dir))
    buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="swiperboxd-sync.zip"'},
    )

@router.get("/extension/version.json")
def extension_version():
    manifest = json.loads((_extension_dir() / "manifest.json").read_text())
    return JSONResponse(
        {"version": manifest.get("version", "0.0.0")},
        headers={"Cache-Control": "public, max-age=300"},
    )

@router.get("/web/{path:path}")
def web_assets(path: str):
    # Resolve and verify the path stays within the web directory
    web_root = os.path.realpath(_WEB_DIR)
    target = os.path.realpath(os.path.join(web_root, path))
    # The trailing separator matters: a bare prefix check would also accept
    # sibling directories such as "web-private".
    if not target.startswith(web_root + os.sep) or not os.path.isfile(target):
        raise HTTPException(status_code=404)
    return FileResponse(target, headers={"Cache-Control": "public, max-age=300"})

