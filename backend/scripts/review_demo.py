"""Local-only review preview. Starts a private, disposable PostgreSQL cluster.

Run from the worktree using the backend virtualenv. No existing DB or secrets
are needed. See docs/review-demo-it.md for launch instructions.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile

BACKEND = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND.parent / "frontend"
WORK = BACKEND / "var" / "review"
DIST = WORK / "dist"
HOST = "127.0.0.1"
PORT = 8188
PG_PORT = 55418
ORIGIN = f"http://{HOST}:{PORT}"

# No account edits, syncs, email, scheduling or external submissions.
_LOCAL_POSTS = re.compile(
    r"/api/v1/(?:analytics/advertising/campaigns/[^/]+/history|"
    r"catalog-monitor/new-items/upload|reports/quarterly|"
    r"exports/(?:excel|powerpoint|csv|bundle|excel-bundle)|auth/logout)"
)
_ADS = "/api/v1/ads-automation/"
_ADS_CAMPAIGN = r"[0-9a-f-]{36}/[0-9]+"
_ADS_GET = re.compile(r"[0-9a-f-]{36}(?:/[0-9]+)?")
_ADS_POST = re.compile(_ADS_CAMPAIGN + r"/(?:policy|preview|approve|undo)")


def allowed(method, path, demo_values=None):
    if path.startswith(_ADS):
        # Only the built-in examples. No account data, schema or evidence imports.
        if demo_values != ["true"]:
            return False
        route = path[len(_ADS):]
        return bool((method == "GET" and _ADS_GET.fullmatch(route))
                    or (method == "POST" and _ADS_POST.fullmatch(route)))
    return method in ("GET", "HEAD") or (method == "POST" and bool(_LOCAL_POSTS.fullmatch(path)))


def offline(event, args):
    """Limit outbound Python sockets in this process to its own private database."""
    if event == "socket.connect" and args[1] != (HOST, PG_PORT):
        raise PermissionError("External connections disabled for local review")
    if event == "socket.getaddrinfo" and args[0] != HOST:
        raise PermissionError("External name resolution disabled for local review")


def clean_environment():
    # Ignore ambient cloud credentials, PG* overrides, application env files
    # and deployment settings. This runs only inside the launcher process.
    for key in list(os.environ):
        if key.upper() not in {
            "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
            "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "LANG", "USER", "USERNAME",
            "PROGRAMFILES", "PROGRAMFILES(X86)", "SYSTEMDRIVE", "NUMBER_OF_PROCESSORS",
        }:
            del os.environ[key]


@contextmanager
def private_db(pg_bin: Path, folder: Path):
    # Never attach to a running cluster. initdb only accepts an empty directory.
    password = secrets.token_hex(32)
    data = folder / "pg"
    def pg(command, *args, **kwargs):
        subprocess.run([str(pg_bin / command), *map(str, args)], check=True, **kwargs)

    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as setup:
        setup.write((password + "\n").encode())
    try:
        pg("initdb", "-D", data, "-U", "review", "-A", "scram-sha-256",
           f"--pwfile={setup.name}", "--no-locale", "-E", "UTF8", "--no-sync")
    finally:
        Path(setup.name).unlink()
    try:
        pg("pg_ctl", "-D", data, "-l", folder / "pg.log", "-w", "-o",
           f"-h {HOST} -p {PG_PORT} -c timezone=UTC -c jit=off", "start")
    except subprocess.CalledProcessError:
        print((folder / "pg.log").read_text(errors="replace"))
        raise
    try:
        # Everything, including migrations, runs inside the newly created cluster.
        yield f"postgresql+asyncpg://review:{password}@{HOST}:{PG_PORT}/postgres"
    finally:
        pg("pg_ctl", "-D", data, "-m", "fast", "-w", "stop")


def mark_slides(raw: bytes) -> bytes:
    """Keep the simulated provenance visible if a demo report leaves the laptop."""
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Inches, Pt

    doc = Presentation(io.BytesIO(raw))
    for slide in doc.slides:
        for shape in slide.shapes:
            frames = [shape.text_frame] if shape.has_text_frame else []
            if shape.has_table:
                frames.extend(cell.text_frame for cell in shape.table.iter_cells())
            for frame in frames:
                for paragraph in frame.paragraphs:
                    for run in paragraph.runs:
                        label = (run.text.replace("Dato effettivo", "Dato simulato").replace("Actual", "Simulated")
                                 .replace("Dati osservati", "Dati simulati").replace("dati osservati", "dati simulati")
                                 .replace("Reported data", "Simulated data").replace("based on observations", "based on simulated data"))
                        if label != run.text:
                            run.text = label
        badge = slide.shapes.add_textbox(doc.slide_width - Inches(2.6), 0, Inches(2.6), Inches(.29))
        badge.fill.solid()
        badge.fill.fore_color.rgb = RGBColor.from_string("713314")
        text = badge.text_frame
        text.margin_top = text.margin_bottom = Pt(2)
        p = text.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER
        p.text = "DEMO · DATI SIMULATI"
        p.font.size, p.font.bold = Pt(11), True
        p.font.color.rgb = RGBColor.from_string("FFFFFF")
    output = io.BytesIO()
    doc.save(output)
    return output.getvalue()


def demo_app(viewer_id, seller_id):
    from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
    from fastapi.staticfiles import StaticFiles
    from app.core.security import create_access_token
    from app.main import app

    @app.middleware("http")
    async def local_only(request, call_next):
        if (request.headers.get("host") != f"{HOST}:{PORT}"
                or request.headers.get("origin", ORIGIN) != ORIGIN
                or not allowed(request.method, request.url.path, request.query_params.getlist("demo"))):
            return JSONResponse({"detail": "Operazione disattivata nella demo locale."}, status_code=403)
        if request.url.path == "/":
            return home()
        response = await call_next(request)
        if response.status_code == 200 and "presentationml.presentation" in response.headers.get("content-type", ""):
            raw = b"".join([chunk async for chunk in response.body_iterator])
            marked = await asyncio.to_thread(mark_slides, raw)
            response.headers["content-length"] = str(len(marked))
            return Response(marked, headers=response.headers)
        return response

    app.mount("/assets", StaticFiles(directory=DIST / "assets"))
    @app.get("/inthezon.svg")
    def icon():
        return FileResponse(DIST / "inthezon.svg")

    @app.get("/{path:path}")
    def home(path=""):
        if path.startswith(("api/", "health/", "dev-fixtures/")):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        # Issue a short-lived session solely inside this one-off database.
        token = create_access_token({"sub": str(viewer_id)})
        filters = json.dumps({"state": {
            "datePreset": "custom", "customStartDate": "2026-10-01",
            "customEndDate": "2026-12-16", "accountIds": [str(seller_id)],
        }, "version": 0})
        nonce = secrets.token_hex(16)
        banner = f"""
        <script nonce="{nonce}">
          localStorage.setItem('access_token', {json.dumps(token)});
          localStorage.removeItem('refresh_token');
          document.addEventListener('click', event => {{
            const link = event.target.closest('a[download]');
            if (link?.download && !link.download.startsWith('DEMO-')) link.download = 'DEMO-' + link.download;
          }}, true);
          const review = new URLSearchParams(location.search).get('demo');
          if (review || sessionStorage.getItem('review-tenant') !== '{seller_id}') {{
            const filters = {filters};
            if (review === 'partial') {{
              filters.state.customStartDate = '2024-01-01';
              filters.state.customEndDate = '2024-03-31';
            }}
            sessionStorage.setItem('review-tenant', '{seller_id}');
            sessionStorage.setItem('inthezon-filters', JSON.stringify(filters));
          }}
        </script>
        <aside style="position:fixed;bottom:0;left:0;right:0;z-index:9999;pointer-events:none;
          background:#713314;color:white;text-align:center;padding:3px;font:600 12px/1.4 system-ui">
          DEMO LOCALE · Dati e verifiche Amazon simulati · Invii disattivati
        </aside>"""
        html = (DIST / "index.html").read_text(encoding="utf-8")
        html = re.sub(r'<link\b[^>]*https://fonts\.[^>]*>', '', html)
        html = html.replace("<body>", "<body>" + banner).replace("<title>", "<title>DEMO · ")
        return HTMLResponse(html, headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": (
                f"default-src 'self'; script-src 'self' 'nonce-{nonce}'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: blob:; frame-ancestors 'none'; form-action 'self'; object-src 'none'"
            ),
        })

    return app


async def serve():
    # Windows creates its own local socket pair during event loop initialization.
    sys.addaudithook(offline)
    import uvicorn
    from app.db.session import AsyncSessionLocal, engine
    from scripts.review_data import populate

    async with AsyncSessionLocal() as db:
        viewer, seller = await populate(db, ORIGIN)
    server = uvicorn.Server(uvicorn.Config(demo_app(viewer, seller), host=HOST, port=PORT,
                                            proxy_headers=False, access_log=False))
    print(f"\nDEMO LOCALE · dati simulati · {ORIGIN}/performance?tab=overview&demo=full", flush=True)
    print(f"Automazioni Ads · approvazioni simulate · {ORIGIN}/ads-automation?demo=full", flush=True)
    async def monitor():
        while not server.should_exit:
            if (WORK / "stop").exists():
                server.should_exit = True
                return
            await asyncio.sleep(1)
    task = asyncio.create_task(monitor())
    try:
        await server.serve()
    finally:
        task.cancel()
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, help="directory with initdb and pg_ctl")
    parser.add_argument("--skip-build", action="store_true", help="reuse the private frontend build")
    parser.add_argument("--stop", action="store_true", help="stop this worktree's running demo")
    args = parser.parse_args()
    WORK.mkdir(exist_ok=True, parents=True)
    stop = WORK / "stop"
    if args.stop:
        stop.touch()
        return
    pg_bin = args.pg_bin or WORK / "postgres" / "bin"
    if not pg_bin.is_dir():
        initdb = shutil.which("initdb")
        if not initdb:
            parser.error("Pass --pg-bin pointing to your local PostgreSQL bin directory.")
        pg_bin = Path(initdb).parent
    pg_bin = pg_bin.resolve()
    for port in (PORT, PG_PORT):
        with socket.socket() as sock:
            sock.bind((HOST, port))
    stop.unlink(missing_ok=True)
    clean_environment()
    if not args.skip_build:
        # Vite normally reads frontend/.env. Don't inherit a production API URL.
        os.environ.update(VITE_API_URL="", VITE_ADS_AUTOMATION_REVIEW="true",
                          VITE_ADS_AUTOMATION_EXAMPLE_ONLY="true")
        subprocess.run(["node", "node_modules/vite/bin/vite.js", "build", "--outDir", str(DIST),
                        "--emptyOutDir"], cwd=FRONTEND, check=True)
    if not (DIST / "index.html").is_file():
        parser.error("Run once without --skip-build.")
    sys.path.insert(0, str(BACKEND))
    with tempfile.TemporaryDirectory(dir=WORK) as tmp:
        folder = Path(tmp)
        os.chdir(folder)  # prevents pydantic-settings reading the real backend .env
        try:
            with private_db(pg_bin, folder) as url:
                os.environ.update(
                    DATABASE_URL=url, APP_ENV="development", JWT_SECRET_KEY=secrets.token_hex(32),
                    APP_SECRET_KEY=secrets.token_hex(32), DEV_FIXTURE_AMAZON_DIR=str(folder / "fixtures"),
                    ENABLE_INPROCESS_SCHEDULER="false", ADS_AUTOMATION_REVIEW="true",
                    REDIS_URL="", CELERY_BROKER_URL="",
                    JWT_ACCESS_TOKEN_EXPIRE_MINUTES="240", CORS_ORIGINS=json.dumps([ORIGIN]),
                    APP_FRONTEND_URL=ORIGIN, APP_API_URL=ORIGIN, AWS_EC2_METADATA_DISABLED="true",
                )
                from alembic import command
                from alembic.config import Config
                config = Config(str(BACKEND / "alembic.ini"))
                config.set_main_option("script_location", str(BACKEND / "app" / "db" / "migrations"))
                command.upgrade(config, "head")
                asyncio.run(serve())
        finally:
            os.chdir(BACKEND)


if __name__ == "__main__":
    main()
