from __future__ import annotations
import os, httpx

class DropboxAdapter:
    """Small official Dropbox HTTP API v2 adapter; optional and token-driven."""
    def __init__(self, token: str | None = None):
        self.token = token or os.getenv("DROPBOX_ACCESS_TOKEN")
        self.base = "https://api.dropboxapi.com/2"
        self.content = "https://content.dropboxapi.com/2"
    def _headers(self):
        if not self.token: raise RuntimeError("DROPBOX_ACCESS_TOKEN no configurado")
        return {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
    def call(self, endpoint: str, payload: dict):
        r = httpx.post(f"{self.base}/{endpoint}", headers=self._headers(), json=payload, timeout=60)
        r.raise_for_status(); return r.json()
    def account(self): return self.call("users/get_current_account", None)
    def list_folder(self, path: str = "", recursive: bool = False):
        return self.call("files/list_folder", {"path": path, "recursive": recursive, "include_deleted": False})
    def search(self, query: str, path: str = ""):
        return self.call("files/search_v2", {"query": query, "options": {"path": path, "max_results": 100}})
    def metadata(self, path: str): return self.call("files/get_metadata", {"path": path})
    def revisions(self, path: str): return self.call("files/list_revisions", {"path": path, "limit": 100})
    def shared_links(self, path: str):
        """Read direct shared links for a path; does not create or modify links."""
        return self.call("sharing/list_shared_links", {"path": path, "direct_only": True})
    def shared_link(self, path: str):
        """Create a link that grants no new audience; existing file permissions still apply."""
        settings = {
            "audience": {".tag": "no_one"},
            "access": {".tag": "viewer"},
            "allow_download": False,
        }
        return self.call("sharing/create_shared_link_with_settings", {"path": path, "settings": settings})
    def create_folder(self, path: str): return self.call("files/create_folder_v2", {"path": path, "autorename": False})
    def create_text(self, path: str, content: str):
        h = {**self._headers(), "Dropbox-API-Arg": __import__('json').dumps({"path": path, "mode": "add", "autorename": False, "mute": False}), "Content-Type": "application/octet-stream"}
        r = httpx.post(f"{self.content}/files/upload", headers=h, content=content.encode(), timeout=120)
        r.raise_for_status(); return r.json()
