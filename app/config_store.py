"""Profiles and preferences on disk; API keys in Windows Credential Manager."""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from storage import publish

logger = logging.getLogger(__name__)

KEYRING_SERVICE = "PDF雙語翻譯工具"

FREE_ENGINES = {
    "google": "Google 渠道",
    "siliconflowfree": "SiliconFlow 免費 LLM",
}
REASONING_LEVELS = ("off", "none", "minimal", "low", "medium", "high")
PROFILE_KINDS = ("api", "local", "free")


class SecretStore:
    """Never fall back to storing credentials in the project directory."""

    def __init__(self):
        self.backend = "keyring"
        try:
            import keyring
            from keyring.backends import fail

            self._keyring = keyring
            if isinstance(keyring.get_keyring(), fail.Keyring):
                raise RuntimeError("no keyring backend")
            probe = f"probe-{uuid.uuid4().hex[:8]}"
            target = f"{KEYRING_SERVICE}/{probe}"
            keyring.set_password(target, probe, "ok")
            ok = keyring.get_password(target, probe) == "ok"
            keyring.delete_password(target, probe)
            if not ok:
                raise RuntimeError("keyring round-trip failed")
        except Exception as exc:  # pragma: no cover - depends on host
            logger.warning("keyring unavailable: %s", type(exc).__name__)
            self.backend = "unavailable"
            self._keyring = None

    def get(self, name: str) -> str | None:
        if self._keyring:
            return (self._keyring.get_password(f"{KEYRING_SERVICE}/{name}", name)
                    or self._keyring.get_password(KEYRING_SERVICE, name))
        return None

    def set(self, name: str, value: str) -> None:
        if self._keyring:
            self._keyring.set_password(f"{KEYRING_SERVICE}/{name}", name, value)
            return
        raise ValueError("Windows 認證管理員無法使用，未儲存金鑰。請先改用免費或免金鑰的本機服務。")

    def delete(self, name: str) -> None:
        if self._keyring:
            for target in (f"{KEYRING_SERVICE}/{name}", KEYRING_SERVICE):
                if self._keyring.get_password(target, name) is not None:
                    self._keyring.delete_password(target, name)


def mask_key(key: str | None) -> str:
    if not key:
        return ""
    return f"{key[:3]}…{key[-4:]}" if len(key) > 10 else "已儲存"


class ConfigStore:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.file = data_dir / "settings.json"
        self.secrets = SecretStore()
        self._lock = threading.RLock()
        self.data = self._load()

    # ---- persistence -------------------------------------------------------
    def _load(self) -> dict[str, Any]:
        default = {"setup_done": False, "active_profile": None, "profiles": [], "prefs": {},
                   "lan": {"enabled": False, "devices": []}}
        if not self.file.exists():
            return default
        try:
            loaded = json.loads(self.file.read_text("utf-8"))
            return {**default, **loaded}
        except Exception:
            logger.exception("settings.json unreadable, starting fresh")
            self.file.replace(self.file.with_suffix(".broken.json"))
            return default

    def _save(self) -> None:
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), "utf-8")
        publish(tmp, self.file)

    # ---- profiles ----------------------------------------------------------
    def _secret_name(self, profile_id: str) -> str:
        return f"profile:{profile_id}"

    def get_api_key(self, profile_id: str) -> str | None:
        return self.secrets.get(self._secret_name(profile_id))

    def public_profile(self, p: dict[str, Any]) -> dict[str, Any]:
        out = dict(p)
        if p["kind"] in ("api", "local"):
            key = self.get_api_key(p["id"])
            out["has_key"] = bool(key)
            out["key_hint"] = mask_key(key)
        return out

    def list_profiles(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self.public_profile(p) for p in self.data["profiles"]]

    def get_profile(self, profile_id: str | None) -> dict[str, Any] | None:
        with self._lock:
            for p in self.data["profiles"]:
                if p["id"] == profile_id:
                    return dict(p)
        return None

    def active_profile(self) -> dict[str, Any] | None:
        return self.get_profile(self.data.get("active_profile"))

    def upsert_profile(self, payload: dict[str, Any]) -> dict[str, Any]:
        kind = payload.get("kind")
        if kind not in PROFILE_KINDS:
            raise ValueError("未知的翻譯服務類型")
        profile = {
            "id": payload.get("id") or uuid.uuid4().hex[:12],
            "kind": kind,
            "name": (payload.get("name") or "").strip()[:60],
        }
        if kind in ("api", "local"):
            base_url = (payload.get("base_url") or "").strip().rstrip("/")
            model = (payload.get("model") or "").strip()
            if not base_url.startswith(("http://", "https://")):
                raise ValueError("API 網址要以 http:// 或 https:// 開頭")
            if not model:
                raise ValueError("請選擇或輸入模型名稱")
            effort = payload.get("reasoning_effort") or "off"
            if effort not in REASONING_LEVELS:
                effort = "off"
            profile.update(
                base_url=base_url,
                model=model,
                reasoning_effort=effort,
                reasoning_supported=bool(payload.get("reasoning_supported")),
                qps=max(1, min(int(payload.get("qps") or 4), 50)),
                term_extraction=bool(payload.get("term_extraction", False)),
            )
            profile["name"] = profile["name"] or f"{model}"
        else:
            engine = payload.get("engine") or "google"
            if engine not in FREE_ENGINES:
                raise ValueError("未知的免費翻譯渠道")
            profile.update(engine=engine, qps=2 if engine != "google" else 4)
            profile["name"] = profile["name"] or FREE_ENGINES[engine]

        with self._lock:
            new_key = payload.get("api_key")
            old = self.get_profile(profile["id"])
            if payload.get("id") and not old:
                raise ValueError("找不到原本的設定，請重新整理")
            if old and old.get("base_url") != profile.get("base_url") and not (new_key or "").strip() and self.get_api_key(profile["id"]):
                raise ValueError("更換 API 網址後，請重新輸入金鑰。")
            if kind in ("api", "local") and new_key is not None and new_key.strip():
                self.secrets.set(self._secret_name(profile["id"]), new_key.strip())
            if kind == "api" and not self.get_api_key(profile["id"]):
                raise ValueError("請輸入 API Key")
            existing = [p for p in self.data["profiles"] if p["id"] != profile["id"]]
            replaced = len(existing) != len(self.data["profiles"])
            if replaced:
                idx = next(i for i, p in enumerate(self.data["profiles"]) if p["id"] == profile["id"])
                existing.insert(idx, profile)
            else:
                existing.append(profile)
            self.data["profiles"] = existing
            cur = self.get_profile(self.data.get("active_profile"))
            # Adding a free fallback must not hijack an active API/local profile.
            keep_paid = kind == "free" and cur is not None and cur.get("kind") != "free"
            if (payload.get("activate", True) and not keep_paid) or not self.data.get("active_profile"):
                self.data["active_profile"] = profile["id"]
            self._save()
        return self.public_profile(profile)

    def delete_profile(self, profile_id: str) -> None:
        with self._lock:
            if not self.get_profile(profile_id):
                raise ValueError("找不到這組設定")
            self.secrets.delete(self._secret_name(profile_id))
            self.data["profiles"] = [p for p in self.data["profiles"] if p["id"] != profile_id]
            if self.data.get("active_profile") == profile_id:
                ranked = sorted(self.data["profiles"], key=lambda p: p.get("kind") == "free")
                self.data["active_profile"] = ranked[0]["id"] if ranked else None
            self._save()

    def activate(self, profile_id: str) -> None:
        with self._lock:
            if not self.get_profile(profile_id):
                raise ValueError("找不到這組設定")
            self.data["active_profile"] = profile_id
            self._save()

    # ---- LAN access ----------------------------------------------------------
    def lan_settings(self) -> dict[str, Any]:
        with self._lock:
            lan = self.data.get("lan") or {}
            return {"enabled": bool(lan.get("enabled")), "devices": [dict(d) for d in lan.get("devices", [])]}

    def _lan(self) -> dict[str, Any]:
        lan = self.data.get("lan")
        if not isinstance(lan, dict):
            lan = self.data["lan"] = {"enabled": False, "devices": []}
        lan.setdefault("devices", [])
        return lan

    def set_lan_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._lan()["enabled"] = bool(enabled)
            self._save()

    def add_lan_device(self, device: dict[str, Any]) -> None:
        with self._lock:
            self._lan()["devices"].append(device)
            self._save()

    def remove_lan_device(self, device_id: str) -> None:
        with self._lock:
            lan = self._lan()
            before = len(lan["devices"])
            lan["devices"] = [d for d in lan["devices"] if d["id"] != device_id]
            if len(lan["devices"]) == before:
                raise ValueError("找不到這台裝置")
            self._save()

    def touch_lan_device(self, device_id: str, ip: str) -> None:
        """Record activity; written to disk at most every 10 minutes per device."""
        with self._lock:
            for d in self._lan()["devices"]:
                if d["id"] == device_id:
                    now = time.time()
                    changed = d.get("ip") != ip
                    d["ip"] = ip
                    if changed or now - d.get("last_seen", 0) > 600:
                        d["last_seen"] = now
                        self._save()
                    return

    def pref(self, name: str, default: Any = None) -> Any:
        with self._lock:
            return self.data.setdefault("prefs", {}).get(name, default)

    def set_pref(self, name: str, value: Any) -> None:
        with self._lock:
            self.data.setdefault("prefs", {})[name] = value
            self._save()

    def finish_setup(self) -> None:
        with self._lock:
            self.data["setup_done"] = True
            self._save()

    def state(self) -> dict[str, Any]:
        with self._lock:
            return {
                "setup_done": self.data["setup_done"],
                "active_profile": self.data.get("active_profile"),
                "profiles": self.list_profiles(),
                "secret_backend": self.secrets.backend,
            }
