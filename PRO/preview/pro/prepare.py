"""Assemble the protected Preview candidate without contacting Vercel or a database."""
import argparse
import json
import shutil
import sys
from pathlib import Path

from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.schema import CreateIndex, CreateTable


PROJECT = Path(__file__).resolve().parents[2]
OVERLAY = Path(__file__).resolve().parent


def assemble(target: Path, *, live: bool = False, demo: bool = False) -> None:
    if live and demo:
        raise ValueError("Select a single deployment profile")
    if live and not (OVERLAY / "live-schema.sql").is_file():
        raise FileNotFoundError("The separately approved protected LIVE profile requires its private SQL fixture")
    target.mkdir(parents=True, exist_ok=False)
    ignored = ("__pycache__", "vendor", ".venv", "node_modules", "dist", "test_*.py", "*.test.js")
    skip = shutil.ignore_patterns(*ignored, *("live.py",) if demo else ())
    shutil.copytree(OVERLAY / "python", target / "python", ignore=skip)
    shutil.copytree(PROJECT / "backend" / "app", target / "python" / "app", ignore=skip)
    shutil.copy2(PROJECT / "preview" / "python" / "prepare_ffmpeg.py", target / "python")
    shutil.copytree(OVERLAY / "node", target / "node", ignore=skip)
    for file in ("package.json", "package-lock.json"):
        shutil.copy2(PROJECT / "preview" / "node" / file, target / "node")
    web = target / "web"
    web.mkdir()
    for file in ("index.html", "package.json", "package-lock.json", "tsconfig.json",
                 "tsconfig.app.json", "tsconfig.node.json", "vite.config.ts"):
        shutil.copy2(PROJECT / "frontend" / file, web)
    shutil.copytree(PROJECT / "frontend" / "src", web / "src")
    public = PROJECT / "frontend" / "public"
    if public.is_dir():
        shutil.copytree(public, web / "public")
    shutil.copy2(OVERLAY / "vercel.json", target)
    if live or demo:
        database, prefix = ("hw7_demo", "hw7-demo") if demo else ("hw7_live_preview", "hw7-08-live")
        topic = f"{prefix}-jobs" if demo else f"{prefix}-preview"
        (target / "python" / "preview_profile.py").write_text(
            f"LIVE = {live!r}\nDEMO = {demo!r}\nDATABASE = {database!r}\nPREFIX = {prefix!r}\nTOPIC = {topic!r}\n",
            encoding="utf-8",
        )
        (target / "node" / "preview-profile.js").write_text(
            f"export const databaseName = {database!r}\nexport const topic = {topic!r}\n"
            f"export const prefix = {prefix!r}\nexport const demo = {str(demo).lower()}\n", encoding="utf-8",
        )
        manifest = target / "python" / "pyproject.toml"
        manifest.write_text(manifest.read_text(encoding="utf-8").replace('"hw7-07-preview"', f'"{topic}"'),
                            encoding="utf-8")
    if demo:
        config = target / "vercel.json"
        build = json.loads(config.read_text(encoding="utf-8"))
        build["services"]["web"]["buildCommand"] = "npm run build -- --mode hw7-demo"
        build["crons"] = [{"path": "/api/demo/maintenance", "schedule": "17 3 * * *"}]
        build["headers"] = [{"source": "/(.*)", "headers": [
            {"key": "X-Content-Type-Options", "value": "nosniff"},
            {"key": "Referrer-Policy", "value": "no-referrer"},
            {"key": "Content-Security-Policy", "value": (
                "default-src 'self'; script-src 'self'; frame-src 'none'; frame-ancestors 'none'; "
                "object-src 'none'; base-uri 'self'; form-action 'self'; "
                "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                "font-src 'self' https://fonts.gstatic.com; img-src 'self' data: blob:; media-src 'self' blob:; "
                "connect-src 'self' https://blob.vercel-storage.com https://*.blob.vercel-storage.com"
            )},
        ]}]
        config.write_text(json.dumps(build, indent=2) + "\n", encoding="utf-8")
    sys.path.insert(0, str(PROJECT / "backend"))
    from app import models
    if demo:
        from app.demo_budget import DemoQuota  # Register the demo tables only in this isolated schema.
    ddl = []
    for table in models.Base.metadata.sorted_tables:
        if not demo and table.name.startswith("hw7_demo_"):
            continue
        ddl.append(str(CreateTable(table, if_not_exists=True).compile(dialect=dialect())).strip())
        ddl.extend(str(CreateIndex(index, if_not_exists=True).compile(dialect=dialect()))
                   for index in sorted(table.indexes, key=lambda item: item.name))
    sql = ";\n\n".join(ddl) + ";\n"
    if demo:
        guard = "DO $$ BEGIN IF current_database() <> 'hw7_demo' THEN RAISE EXCEPTION 'Wrong database'; END IF; END $$;"
        seed = ("INSERT INTO hw7_demo_quota "
                "(id,enabled,unit_limit,money_limit,units_used,units_held,spent,held) "
                "VALUES (1,false,10,500000,0,0,0,0) ON CONFLICT (id) DO NOTHING;")
        mime = "ALTER TABLE hw7_pro_jobs ALTER COLUMN media_type TYPE VARCHAR(128);"
        sql = f"BEGIN;\n{guard}\n{sql}\n{mime}\n{seed}\nCOMMIT;\n"
    if live:
        guard = "DO $$ BEGIN IF current_database() <> 'hw7_live_preview' THEN RAISE EXCEPTION 'Wrong database'; END IF; END $$;"
        sql = f"BEGIN;\n{guard}\n{sql}\n{(OVERLAY / 'live-schema.sql').read_text(encoding='utf-8')}\nCOMMIT;\n"
    (target / "schema.sql").write_text(sql, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument("--live", action="store_true", help="Assemble the isolated, disabled-by-default LIVE Preview")
    profile.add_argument("--demo", action="store_true", help="Assemble the separate public demo, with AI paused")
    args = parser.parse_args()
    assemble(args.output.resolve(), live=args.live, demo=args.demo)
