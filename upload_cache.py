"""Content-addressed MediaKit file IDs. Never stores API keys or upload URLs."""
import hashlib
import json
from pathlib import Path
import threading
import time

LIFETIME = 30 * 86400
EXPIRY_MARGIN = 300


def credential_scope(key):
    # Namespace references by credential to avoid reusing a different account's file ID.
    # This identifier is never returned to the browser, and contains no key bytes.
    return hashlib.sha256(("VideoTrans-upload-scope\0" + key).encode("utf-8")).hexdigest()


class UploadCache:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()
        self.entries = {}
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("entries"), dict):
                    raise ValueError("Unsupported cache format")
                self.entries = data["entries"]
            except (OSError, ValueError):
                raise RuntimeError("上传缓存索引无法读取。请保留 data/upload-cache.json 并检查后重新启动。") from None

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"version":1, "entries":self.entries}, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)

    @staticmethod
    def _id(scope, digest):
        return scope + ":" + digest

    def get(self, scope, digest, now=None):
        now = time.time() if now is None else now
        with self.lock:
            value = self.entries.get(self._id(scope,digest))
            if not value or value.get("invalidated") or value.get("expires_at",0) <= now + EXPIRY_MARGIN:
                return None
            if value.get("sha256") != digest or not value.get("file_id","").startswith("mediakit://"):
                return None
            return dict(value)

    def record(self, scope, digest, file_id, *, size, name, uploaded_at=None):
        if len(digest) != 64 or not file_id.startswith("mediakit://"):
            raise ValueError("上传缓存记录无效。")
        uploaded_at = time.time() if uploaded_at is None else uploaded_at
        with self.lock:
            value = {"sha256":digest,"file_id":file_id,"size":size,"name":name,
                     "uploaded_at":uploaded_at,"expires_at":uploaded_at+LIFETIME,
                     "reuse_count":0,"last_used_at":uploaded_at}
            self.entries[self._id(scope,digest)] = value
            self._save()
            return dict(value)

    def touch(self, scope, digest):
        with self.lock:
            value = self.entries.get(self._id(scope,digest))
            if value:
                value["reuse_count"] = value.get("reuse_count",0)+1
                value["last_used_at"] = time.time()
                self._save()

    def invalidate(self, scope, digest):
        with self.lock:
            value = self.entries.get(self._id(scope,digest))
            if value:
                value["invalidated"] = True
                self._save()

    def public(self, scope):
        now=time.time()
        with self.lock:
            rows=[]
            for cache_id,value in self.entries.items():
                if not cache_id.startswith(scope+":"):
                    continue
                row={k:v for k,v in value.items() if k != "file_id"}
                row["status"]="invalid" if value.get("invalidated") else "expired" if value.get("expires_at",0) <= now+EXPIRY_MARGIN else "valid"
                rows.append(row)
            return sorted(rows,key=lambda row:row.get("uploaded_at",0),reverse=True)
