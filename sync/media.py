"""Copies media files (post images, subscriber photos) referenced by pulled rows.

File names are deterministic (`<message>_<n>.jpg`, `subscriber_<uid>_<photo>.jpg`),
so an existing destination file is never re-fetched.
"""
import base64
import os
import shutil
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional


class MediaAuthError(Exception):
    """The media URL refused our credentials (or wants some and we sent none)."""


class MediaFetcher:
    def __init__(self, dest_dir: Optional[Path], source_url: Optional[str] = None,
                 source_dir: Optional[Path] = None, dry_run: bool = False, enabled: bool = True,
                 user: Optional[str] = None, password: Optional[str] = None):
        self.dest_dir = Path(dest_dir) if dest_dir else None
        self.source_url = source_url
        self.source_dir = Path(source_dir) if source_dir else None
        self.dry_run = dry_run
        self._authorization = None
        if user is not None and password is not None:
            token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
            self._authorization = f"Basic {token}"
        self.enabled = enabled and self.dest_dir is not None and bool(self.source_url or self.source_dir)
        self.copied = 0       # files written (or that would be, in a dry run)
        self.present = 0      # already at the destination
        self.missing = []     # not found at the source: reported, not fatal
        self.skipped = 0      # media sync disabled / not configured

    def fetch(self, file_name: str) -> None:
        if not file_name:
            return
        if not self.enabled:
            self.skipped += 1
            return
        target = self.dest_dir / file_name
        if target.exists():
            self.present += 1
            return
        if self.dry_run:
            self.copied += 1
            return

        self.dest_dir.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".part")
        try:
            if self.source_dir is not None:
                source = self.source_dir / file_name
                if not source.exists():
                    self.missing.append(file_name)
                    return
                shutil.copyfile(source, partial)
            else:
                url = f"{self.source_url}/{urllib.parse.quote(file_name)}"
                try:
                    request = urllib.request.Request(url)
                    if self._authorization:
                        # unredirected: never forwarded to another host by a redirect
                        request.add_unredirected_header("Authorization", self._authorization)
                    with urllib.request.urlopen(request, timeout=30) as response, open(partial, "wb") as out:
                        shutil.copyfileobj(response, out)
                except urllib.error.HTTPError as exc:
                    if exc.code == 404:
                        self.missing.append(file_name)
                        return
                    if exc.code in (401, 403):
                        hint = "check media_user / media_password" if self._authorization else "set media_user and media_password"
                        raise MediaAuthError(f"{self.source_url} answered HTTP {exc.code}: {hint}") from None
                    raise
            os.replace(partial, target)
            self.copied += 1
        finally:
            if partial.exists():
                partial.unlink()
