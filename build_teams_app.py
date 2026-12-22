"""Build the Teams app package (manifest.json + icons -> ZIP) for the Azure Bot.

  uv run build_teams_app.py                # build, bumping the patch version (1.0.0 -> 1.0.1)
  uv run build_teams_app.py --no-bump      # rebuild with the same version
  uv run build_teams_app.py --name "RFQ Agent" --scopes personal,team

Output: teams_app/teams-app-<version>.zip  -> Teams > Apps > Manage your apps >
        Upload an app > Upload a custom app

What it does:
  * bots[0].botId = CONNECTIONS__SERVICE_CONNECTION__SETTINGS__CLIENTID from .env
  * keeps the Teams app "id" stable across builds (stored in teams_app/manifest.json) -
    a new id would make Teams treat every upload as a different app
  * bumps "version" (Teams requires a higher version to update an installed app)
  * creates color.png (192x192) and outline.png (32x32) unless you put your own there
  * validates the package and zips the files at the ZIP ROOT (a nested folder is rejected)
"""

import argparse
import json
import re
import struct
import sys
import uuid
import zipfile
import zlib
from os import environ
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(override=True)

APP_DIR = Path(__file__).parent / "teams_app"
MANIFEST = APP_DIR / "manifest.json"
SCHEMA_VERSION = "1.19"
GUID_RE = re.compile(r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")
VALID_SCOPES = {"personal", "team", "groupChat"}


# ---------------------------------------------------------------- icons (stdlib PNG)
def _png(width: int, height: int, pixel) -> bytes:
    """Encode an RGBA PNG; pixel(x, y) -> (r, g, b, a)."""
    raw = b"".join(
        b"\x00" + b"".join(bytes(pixel(x, y)) for x in range(width)) for y in range(height)
    )

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def _hex_rgb(color: str) -> tuple[int, int, int]:
    c = color.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def color_icon(accent: str) -> bytes:
    """192x192: accent background with a white chat bubble."""
    bg = (*_hex_rgb(accent), 255)
    white = (255, 255, 255, 255)

    def px(x, y):
        in_bubble = ((x - 96) / 58) ** 2 + ((y - 88) / 44) ** 2 <= 1        # ellipse body
        in_tail = 60 <= x <= 92 and 118 <= y <= 150 and (x - 60) >= (y - 118)  # little tail
        dots = any((x - cx) ** 2 + (y - 88) ** 2 <= 64 for cx in (70, 96, 122))
        if (in_bubble or in_tail) and not dots:
            return white
        return bg

    return _png(192, 192, px)


def outline_icon() -> bytes:
    """32x32: white ring on transparent (Teams requires white + transparent only)."""
    def px(x, y):
        d = ((x - 15.5) ** 2 + (y - 15.5) ** 2) ** 0.5
        return (255, 255, 255, 255) if 10 <= d <= 13.5 else (0, 0, 0, 0)

    return _png(32, 32, px)


def png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()[:24]
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        sys.exit(f"{path.name} is not a PNG")
    return struct.unpack(">II", data[16:24])


# ---------------------------------------------------------------- manifest
def bump(version: str) -> str:
    major, minor, patch = (int(p) for p in version.split("."))
    return f"{major}.{minor}.{patch + 1}"


def build_manifest(args, bot_id: str) -> dict:
    old = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.exists() else {}
    app_id = old.get("id") or str(uuid.uuid4())
    version = old.get("version", "0.9.9")
    if not old or not args.no_bump:
        version = bump(version) if old else "1.0.0"

    name = args.name or old.get("name", {}).get("short") or environ.get("TEAMS_APP_NAME", "DeepAgent")
    accent = args.accent or old.get("accentColor") or "#5B5FC7"
    scopes = (args.scopes.split(",") if args.scopes
              else old.get("bots", [{}])[0].get("scopes") or ["personal", "team", "groupChat"])
    developer = old.get("developer") or {
        "name": environ.get("TEAMS_APP_DEVELOPER", "Internal"),
        "websiteUrl": "https://example.com",
        "privacyUrl": "https://example.com/privacy",
        "termsOfUseUrl": "https://example.com/terms",
    }
    return {
        "$schema": f"https://developer.microsoft.com/json-schemas/teams/v{SCHEMA_VERSION}/MicrosoftTeams.schema.json",
        "manifestVersion": SCHEMA_VERSION,
        "version": version,
        "id": app_id,
        "developer": developer,
        "name": {"short": name[:30], "full": old.get("name", {}).get("full") or f"{name} - team assistant"},
        "description": old.get("description") or {
            "short": "Deep agent with shared team memory",
            "full": "Self-hosted LangChain deep agent. Answers questions, follows the team's SOPs "
                    "and asks for approval before it acts or saves team notes.",
        },
        "icons": {"color": "color.png", "outline": "outline.png"},
        "accentColor": accent,
        "bots": [{
            "botId": bot_id,
            "scopes": scopes,
            "supportsFiles": False,
            "isNotificationOnly": False,
            "commandLists": [{
                "scopes": scopes,
                "commands": [
                    {"title": "/memory", "description": "List this team's shared memory"},
                    {"title": "hello", "description": "Say hi"},
                ],
            }],
        }],
        "permissions": ["identity", "messageTeamMembers"],
        "validDomains": [],
    }


def validate(m: dict) -> list[str]:
    errors = []
    if not GUID_RE.match(m["bots"][0]["botId"]):
        errors.append("bots[0].botId is not a GUID - use the Azure Bot's Microsoft App ID")
    if not GUID_RE.match(m["id"]):
        errors.append("id is not a GUID")
    if not re.fullmatch(r"\d+\.\d+\.\d+", m["version"]):
        errors.append("version must look like 1.0.0")
    bad = set(m["bots"][0]["scopes"]) - VALID_SCOPES
    if bad:
        errors.append(f"unknown scopes {sorted(bad)}; allowed: {sorted(VALID_SCOPES)}")
    for key in ("websiteUrl", "privacyUrl", "termsOfUseUrl"):
        if not m["developer"].get(key, "").startswith("https://"):
            errors.append(f"developer.{key} must start with https://")
    if len(m["name"]["short"]) > 30:
        errors.append("name.short must be <= 30 characters")
    if len(m["description"]["short"]) > 80:
        errors.append("description.short must be <= 80 characters")
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", m["accentColor"]):
        errors.append("accentColor must look like #5B5FC7")
    for file, size in (("color.png", (192, 192)), ("outline.png", (32, 32))):
        actual = png_size(APP_DIR / file)
        if actual != size:
            errors.append(f"{file} is {actual[0]}x{actual[1]}, must be {size[0]}x{size[1]}")
    return errors


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--no-bump", action="store_true", help="keep the current version")
    p.add_argument("--name", help="short app name shown in Teams (max 30 chars)")
    p.add_argument("--scopes", help="comma list of personal,team,groupChat")
    p.add_argument("--accent", help="accent colour, e.g. #5B5FC7")
    args = p.parse_args()

    bot_id = environ.get("CONNECTIONS__SERVICE_CONNECTION__SETTINGS__CLIENTID", "").strip()
    if not bot_id:
        sys.exit("CONNECTIONS__SERVICE_CONNECTION__SETTINGS__CLIENTID is not set in .env "
                 "(the Azure Bot's Microsoft App ID).")

    APP_DIR.mkdir(exist_ok=True)
    manifest = build_manifest(args, bot_id)
    for file, make in (("color.png", lambda: color_icon(manifest["accentColor"])),
                       ("outline.png", outline_icon)):
        if not (APP_DIR / file).exists():  # keep your own icons if you dropped them in
            (APP_DIR / file).write_bytes(make())
            print(f"created teams_app/{file}")

    errors = validate(manifest)
    if errors:
        sys.exit("Package NOT built:\n  - " + "\n  - ".join(errors))

    MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    out = APP_DIR / f"teams-app-{manifest['version']}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for file in ("manifest.json", "color.png", "outline.png"):
            z.write(APP_DIR / file, arcname=file)  # arcname = ZIP root, no folder

    print(f"""
built   {out.relative_to(Path(__file__).parent)}
app id  {manifest['id']}   (stable - don't change it)
version {manifest['version']}
botId   {bot_id}   (= Azure Bot Microsoft App ID)
scopes  {', '.join(manifest['bots'][0]['scopes'])}

Next: Teams > Apps > Manage your apps > Upload an app > Upload a custom app > pick the zip.
Already installed? Upload the new zip the same way; Teams updates it because the version is higher.""")


if __name__ == "__main__":
    main()
