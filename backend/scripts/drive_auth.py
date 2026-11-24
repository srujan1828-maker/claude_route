"""One-time Google Drive OAuth2 setup script for WebChat Bridge.

Obtains a refresh token scoped to ``drive.file`` and creates an initial
``bridge_log.jsonl`` file in Google Drive, then prints ``.env`` variables.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

import httpx
from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/drive.file"]
DRIVE_FILES_URL = "https://www.googleapis.com/drive/v3/files"


def create_empty_drive_file(access_token: str, file_name: str = "bridge_log.jsonl") -> str:
    """Create an initial empty JSONL file in Google Drive and return its file_id."""
    resp = httpx.post(
        DRIVE_FILES_URL,
        headers={"Authorization": f"Bearer {access_token}"},
        json={"name": file_name, "mimeType": "application/x-ndjson"},
        timeout=30.0,
    )
    resp.raise_for_status()
    data = resp.json()
    file_id = data.get("id")
    if not file_id:
        raise RuntimeError(f"Drive API response did not include file id: {data}")
    return str(file_id)


def _build_flow(
    client_secrets: str | None,
    client_id: str | None,
    client_secret: str | None,
) -> tuple[InstalledAppFlow, str, str]:
    if client_secrets:
        path = Path(client_secrets)
        if not path.is_file():
            raise FileNotFoundError(f"Client secrets file not found: {path}")
        flow = InstalledAppFlow.from_client_secrets_file(str(path), scopes=SCOPES)
        cfg = flow.client_config
        return flow, str(cfg["client_id"]), str(cfg["client_secret"])

    if not client_id:
        client_id = input("Google OAuth Client ID: ").strip()
    if not client_secret:
        client_secret = getpass.getpass("Google OAuth Client Secret: ").strip()

    if not client_id or not client_secret:
        raise ValueError("Both client_id and client_secret are required.")

    client_config = {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }
    flow = InstalledAppFlow.from_client_config(client_config, scopes=SCOPES)
    return flow, client_id, client_secret


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Authorize WebChat Bridge for Google Drive single-file log sync."
    )
    parser.add_argument(
        "--client-secrets",
        help="Path to downloaded Google OAuth Desktop client_secret.json file",
    )
    parser.add_argument("--client-id", help="Google OAuth Client ID")
    parser.add_argument("--client-secret", help="Google OAuth Client Secret")
    parser.add_argument(
        "--file-name",
        default="bridge_log.jsonl",
        help="Initial Drive file name to create (default: bridge_log.jsonl)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="Local callback server port (default: 0 for ephemeral port)",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Print authorization URL instead of opening a browser automatically",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.client_secrets and not args.client_id:
        secrets_input = input(
            "Path to client_secret.json (leave blank to enter client ID/secret): "
        ).strip()
        if secrets_input:
            args.client_secrets = secrets_input

    flow, client_id, client_secret = _build_flow(
        args.client_secrets,
        args.client_id,
        args.client_secret,
    )
    creds = flow.run_local_server(
        port=args.port,
        open_browser=not args.no_browser,
        access_type="offline",
        prompt="consent",
    )
    if not creds.refresh_token:
        print(
            "Warning: No refresh_token returned. Revoke prior access and retry with consent.",
            file=sys.stderr,
        )

    file_id = create_empty_drive_file(creds.token, file_name=args.file_name)

    print("\n# Add these lines to backend/.env:")
    print(f"GOOGLE_CLIENT_ID={client_id}")
    print(f"GOOGLE_CLIENT_SECRET={client_secret}")
    print(f"GOOGLE_REFRESH_TOKEN={creds.refresh_token or ''}")
    print(f"DRIVE_FILE_ID={file_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
