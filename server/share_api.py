"""Knowledge-base projects, exports/imports, sharing (links + API keys), auth and audit routes."""
import hashlib
import hmac
import re
import secrets
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from docintel.export import FORMATS

from . import config, db, transfer
from .kb import METHODS, KBError, kb, _COLL
from .tasks import export_collection_task, export_document_task, import_collection_task

router = APIRouter()
_ID = re.compile(r"^[0-9a-f]{16}$")
COOKIE = "docintel_admin"

# Routes reachable without the admin token: they carry their own credential (share token/password or API key).
PUBLIC = re.compile(r"^/api/(shares/[A-Za-z0-9_-]{20,}/(search|info)|v1/.*|auth/(login|logout|status))$")


def is_admin(request: Request) -> bool:
    if not config.ADMIN_TOKEN:
        return True  # local single-user mode (server bound to 127.0.0.1); sharing is disabled in this mode
    auth = request.headers.get("authorization", "")
    tok = request.cookies.get(COOKIE) or (auth[7:] if auth.lower().startswith("bearer ") else "")
    return hmac.compare_digest(tok.encode(), config.ADMIN_TOKEN.encode())


def ip(request: Request) -> str:
    return request.client.host if request.client else "?"


# shortcut: in-memory, per-process limiter; use Redis if the API runs as several processes.
_hits: dict = defaultdict(deque)


def rate_limit(key: str):
    now, q = time.monotonic(), _hits[key]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= config.RATE_LIMIT:
        raise HTTPException(429, f"rate limit: {config.RATE_LIMIT} requests per minute")
    q.append(now)


def need_sharing():
    if not config.SHARING:
        raise HTTPException(403, "sharing is disabled; set DOCINTEL_ADMIN_TOKEN and DOCINTEL_SHARING=1 to enable it")


def need_collection(name: str) -> str:
    if not _COLL.match(name) or not db.one("SELECT 1 FROM collections WHERE name=%s", name):
        raise HTTPException(404, "collection not found")
    return name


def _uuid(v: str) -> str:
    try:
        return str(uuid.UUID(v))
    except ValueError:
        raise HTTPException(400, "invalid id")


# ---------------- auth ----------------

class Login(BaseModel):
    token: str


@router.post("/api/auth/login")
def login(body: Login, request: Request, response: Response):
    if not config.ADMIN_TOKEN:
        return {"ok": True, "auth_required": False}
    rate_limit(f"login:{ip(request)}")
    if not hmac.compare_digest(body.token.encode(), config.ADMIN_TOKEN.encode()):
        db.audit("auth.failed", None, None, ip(request))
        raise HTTPException(401, "wrong admin token")
    response.set_cookie(COOKIE, body.token, httponly=True, samesite="strict", max_age=7 * 86400)
    db.audit("auth.login", None, None, ip(request))
    return {"ok": True}


@router.post("/api/auth/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE)
    return {"ok": True}


@router.get("/api/auth/status")
def auth_status(request: Request):
    return {"auth_required": bool(config.ADMIN_TOKEN), "authenticated": is_admin(request),
            "sharing_enabled": config.SHARING, "rate_limit_per_minute": config.RATE_LIMIT}


# ---------------- projects (knowledge base) ----------------

class ProjectReq(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = None


@router.get("/api/projects")
def list_projects():
    return db.q("SELECT p.*, coalesce(array_agg(pc.collection) FILTER (WHERE pc.collection IS NOT NULL), '{}') AS collections "
                "FROM projects p LEFT JOIN project_collections pc ON pc.project_id=p.id GROUP BY p.id ORDER BY p.created_at")


@router.post("/api/projects")
def create_project(r: ProjectReq):
    if db.one("SELECT 1 FROM projects WHERE name=%s", r.name):
        raise HTTPException(409, "project exists")
    return db.one("INSERT INTO projects (name, description) VALUES (%s,%s) RETURNING *", r.name, r.description)


@router.get("/api/projects/{pid}")
def get_project(pid: str):
    p = db.one("SELECT * FROM projects WHERE id=%s", _uuid(pid))
    if not p:
        raise HTTPException(404, "project not found")
    colls = [c["collection"] for c in db.q("SELECT collection FROM project_collections WHERE project_id=%s", pid)]
    docs = db.q("SELECT id, filename, format, extract_status, vector_status, collection, chunk_count, updated_at "
                "FROM documents WHERE collection = ANY(%s) AND vector_status='stored' ORDER BY updated_at DESC", colls)
    return p | {"collections": colls, "documents": docs}


@router.delete("/api/projects/{pid}")
def delete_project(pid: str):
    db.q("DELETE FROM projects WHERE id=%s", _uuid(pid))  # collections and documents stay: other projects may use them
    return {"ok": True}


class AttachReq(BaseModel):
    collection: str


@router.post("/api/projects/{pid}/collections")
def attach(pid: str, r: AttachReq):
    need_collection(r.collection)
    if not db.one("SELECT 1 FROM projects WHERE id=%s", _uuid(pid)):
        raise HTTPException(404, "project not found")
    db.q("INSERT INTO project_collections (project_id, collection) VALUES (%s,%s) ON CONFLICT DO NOTHING", pid, r.collection)
    return {"ok": True}


@router.delete("/api/projects/{pid}/collections/{name}")
def detach(pid: str, name: str):
    db.q("DELETE FROM project_collections WHERE project_id=%s AND collection=%s", _uuid(pid), name)
    return {"ok": True}


# ---------------- exports / imports ----------------

class DocExportReq(BaseModel):
    formats: list[str] = Field(default_factory=lambda: list(FORMATS))
    include_original: bool = True


@router.post("/api/exports/documents/{doc_id}")
def export_document(doc_id: str, r: DocExportReq, request: Request):
    if not _ID.match(doc_id):
        raise HTTPException(400, "invalid document id")
    d = db.one("SELECT extract_status FROM documents WHERE id=%s", doc_id)
    if not d:
        raise HTTPException(404, "document not found")
    if d["extract_status"] in ("pending", "running", "failed", "imported"):
        raise HTTPException(400, f"no extraction to export (extraction status {d['extract_status']})")
    bad = set(r.formats) - set(FORMATS)
    if bad or not r.formats:
        raise HTTPException(400, f"formats must be a non-empty subset of {FORMATS}")
    t = db.one("INSERT INTO transfers (kind, target, params) VALUES ('export_document',%s,%s) RETURNING id", doc_id,
               {"formats": r.formats, "include_original": r.include_original})["id"]
    export_document_task.delay(str(t), doc_id, r.formats, r.include_original)
    db.audit("export.document.requested", doc_id, {"transfer": str(t), "formats": r.formats}, ip(request))
    return {"export_id": str(t)}


class CollExportReq(BaseModel):
    doc_id: str | None = None
    snapshot: bool = False


@router.post("/api/exports/collections/{name}")
def export_collection(name: str, r: CollExportReq, request: Request):
    need_collection(name)
    if r.doc_id and not _ID.match(r.doc_id):
        raise HTTPException(400, "invalid document id")
    t = db.one("INSERT INTO transfers (kind, target, params) VALUES ('export_collection',%s,%s) RETURNING id", name,
               {"doc_id": r.doc_id, "snapshot": r.snapshot})["id"]
    export_collection_task.delay(str(t), name, r.doc_id, r.snapshot)
    db.audit("export.collection.requested", name, {"transfer": str(t), "doc_id": r.doc_id}, ip(request))
    return {"export_id": str(t)}


def _transfer(tid: str, kinds: tuple) -> dict:
    t = db.one("SELECT * FROM transfers WHERE id=%s", _uuid(tid))
    if not t or t["kind"] not in kinds:
        raise HTTPException(404, "not found")
    return t | {"download": t["status"] == "completed" and t["kind"].startswith("export")
                and (transfer.tdir(tid) / "package.zip").exists()}


@router.get("/api/exports/{tid}")
def get_export(tid: str):
    return _transfer(tid, ("export_document", "export_collection"))


@router.get("/api/exports/{tid}/download")
def download_export(tid: str, request: Request):
    t = _transfer(tid, ("export_document", "export_collection"))
    if not t["download"]:
        raise HTTPException(409, f"export is {t['status']}, not downloadable")
    db.audit("export.download", t["target"], {"transfer": tid}, ip(request))
    stem = t["target"] if t["kind"] == "export_collection" else \
        (db.one("SELECT filename FROM documents WHERE id=%s", t["target"]) or {"filename": t["target"]})["filename"].rsplit(".", 1)[0]
    return FileResponse(transfer.tdir(tid) / "package.zip", filename=f"{stem}.{t['kind'].split('_')[1]}-export.zip",
                        media_type="application/zip")


@router.get("/api/transfers")
def list_transfers(limit: int = 50):
    return db.q("SELECT id, kind, target, params, status, detail, error, size, result, created_at, finished_at "
                "FROM transfers ORDER BY created_at DESC LIMIT %s", min(limit, 200))


@router.post("/api/imports/collections")
async def import_collection(file: UploadFile, request: Request, target: str | None = Form(None)):
    if target and not _COLL.match(target):
        raise HTTPException(400, "collection name: 1-64 chars of letters, digits, _ or -")
    t = db.one("INSERT INTO transfers (kind, target, params) VALUES ('import_collection',%s,%s) RETURNING id",
               target or "(from package)", {"filename": file.filename})["id"]
    d = transfer.tdir(str(t))
    d.mkdir(parents=True, exist_ok=True)
    path, size, limit = d / "upload.zip", 0, config.MAX_UPLOAD_MB * 2**20 * 10
    with open(path, "wb") as w:
        while b := await file.read(2**20):
            size += len(b)
            if size > limit:
                w.close()
                path.unlink()
                transfer.set_status(t, status="failed", error="package too large")
                raise HTTPException(413, "package too large")
            w.write(b)
    import_collection_task.delay(str(t), str(path), target)
    db.audit("import.collection.requested", target, {"transfer": str(t), "size": size}, ip(request))
    return {"import_id": str(t)}


@router.get("/api/imports/{tid}")
def get_import(tid: str):
    return _transfer(tid, ("import_collection",))


# ---------------- share links ----------------

def _hash_pw(pw: str) -> str:
    salt = secrets.token_bytes(16)
    return "scrypt$" + salt.hex() + "$" + hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def _check_pw(pw: str, stored: str) -> bool:
    _, salt, h = stored.split("$")
    return hmac.compare_digest(hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex(), h)


class ShareReq(BaseModel):
    password: str | None = Field(None, min_length=6, max_length=200)
    expires_days: int | None = Field(None, ge=1, le=365)


@router.post("/api/shares/collections/{name}")
def create_share(name: str, r: ShareReq, request: Request):
    need_sharing()
    need_collection(name)
    sid = secrets.token_urlsafe(24)
    exp = datetime.now(timezone.utc) + timedelta(days=r.expires_days) if r.expires_days else None
    db.q("INSERT INTO shares (id, collection, password_hash, expires_at) VALUES (%s,%s,%s,%s)",
         sid, name, _hash_pw(r.password) if r.password else None, exp)
    db.audit("share.created", name, {"share": sid[:6] + "…", "password": bool(r.password), "expires_at": str(exp)}, ip(request))
    return {"id": sid, "collection": name, "expires_at": exp, "password": bool(r.password),
            "search_endpoint": f"/api/shares/{sid}/search", "permissions": "read-only search"}


@router.get("/api/shares")
def list_shares():
    return db.q("SELECT id, collection, password_hash IS NOT NULL AS password, expires_at, revoked_at, created_at, "
                "last_used_at, uses FROM shares ORDER BY created_at DESC")


@router.delete("/api/shares/{sid}")
def revoke_share(sid: str, request: Request):
    if not db.q("UPDATE shares SET revoked_at=now() WHERE id=%s AND revoked_at IS NULL RETURNING id", sid):
        raise HTTPException(404, "share not found or already revoked")
    db.audit("share.revoked", sid[:6] + "…", None, ip(request))
    return {"ok": True}


def _live_share(sid: str) -> dict:
    s = db.one("SELECT * FROM shares WHERE id=%s", sid)
    # One message for every failure: never reveal whether a token existed.
    if not s or s["revoked_at"] or (s["expires_at"] and s["expires_at"] < datetime.now(timezone.utc)):
        raise HTTPException(404, "share link not found, revoked or expired")
    return s


@router.get("/api/shares/{sid}/info")
def share_info(sid: str, request: Request):
    rate_limit(f"share:{sid}:{ip(request)}")
    s = _live_share(sid)
    return {"collection": s["collection"], "password_required": bool(s["password_hash"]), "expires_at": s["expires_at"],
            "permissions": "read-only search"}


class PublicSearch(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(10, ge=1, le=50)
    doc_ids: list[str] | None = None
    filters: dict | None = None
    mode: str = "hybrid"
    password: str | None = None


def _public_hits(hits):
    keep = ("chunk_id", "doc_id", "filename", "page", "pages", "section", "type", "text", "sources", "score",
            "similarity", "keyword_score", "evidence", "chunk_status")
    return [{k: h.get(k) for k in keep} for h in hits]


def _public_search(coll: str, r: PublicSearch):
    if r.doc_ids and any(not _ID.match(i) for i in r.doc_ids):
        raise HTTPException(400, "invalid document id")
    try:
        hits = kb.search(r.query, collection=coll, doc_ids=r.doc_ids, filters=r.filters, limit=r.limit, mode=r.mode)
    except KBError as e:
        raise HTTPException(e.status, str(e))
    return {"query": r.query, "collection": coll, "method": METHODS.get(r.mode), "min_similarity": config.MIN_SIMILARITY,
            "results": _public_hits(hits)}


@router.post("/api/shares/{sid}/search")
def share_search(sid: str, r: PublicSearch, request: Request):
    rate_limit(f"share:{sid}:{ip(request)}")
    s = _live_share(sid)
    if s["password_hash"]:
        pw = r.password or request.headers.get("x-share-password") or ""
        if not _check_pw(pw, s["password_hash"]):
            db.audit("share.denied", sid[:6] + "…", None, ip(request))
            raise HTTPException(401, "password required" if not pw else "wrong password")
    db.q("UPDATE shares SET uses=uses+1, last_used_at=now() WHERE id=%s", sid)
    db.audit("share.search", sid[:6] + "…", {"collection": s["collection"]}, ip(request))
    return _public_search(s["collection"], r)


# ---------------- API keys ----------------

class KeyReq(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    collections: list[str] = Field(min_length=1)
    expires_days: int | None = Field(None, ge=1, le=365)
    can_write: bool = False  # ingestion: upload, process, delete vectors in its collections


@router.post("/api/api-keys")
def create_key(r: KeyReq, request: Request):
    need_sharing()
    for c in r.collections:
        need_collection(c)
    key = "dik_" + secrets.token_urlsafe(32)
    exp = datetime.now(timezone.utc) + timedelta(days=r.expires_days) if r.expires_days else None
    row = db.one("INSERT INTO api_keys (name, prefix, key_hash, collections, expires_at, can_write) "
                 "VALUES (%s,%s,%s,%s,%s,%s) RETURNING id, name, prefix, collections, expires_at, can_write, created_at",
                 r.name, key[:10], hashlib.sha256(key.encode()).hexdigest(), r.collections, exp, r.can_write)
    db.audit("api_key.created", str(row["id"]), {"name": r.name, "collections": r.collections,
                                                  "can_write": r.can_write}, ip(request))
    return row | {"key": key, "note": "Shown once. Store it now; only its hash is kept."}


@router.get("/api/api-keys")
def list_keys():
    return db.q("SELECT id, name, prefix, collections, can_write, expires_at, revoked_at, created_at, last_used_at, uses "
                "FROM api_keys ORDER BY created_at DESC")


@router.delete("/api/api-keys/{kid}")
def revoke_key(kid: str, request: Request):
    if not db.q("UPDATE api_keys SET revoked_at=now() WHERE id=%s AND revoked_at IS NULL RETURNING id", _uuid(kid)):
        raise HTTPException(404, "key not found or already revoked")
    db.audit("api_key.revoked", kid, None, ip(request))
    return {"ok": True}


def _key(request: Request) -> dict:
    auth = request.headers.get("authorization", "")
    key = auth[7:] if auth.lower().startswith("bearer ") else request.headers.get("x-api-key", "")
    k = db.one("SELECT * FROM api_keys WHERE key_hash=%s", hashlib.sha256(key.encode()).hexdigest()) if key else None
    if not k or k["revoked_at"] or (k["expires_at"] and k["expires_at"] < datetime.now(timezone.utc)):
        raise HTTPException(401, "invalid, revoked or expired API key")
    rate_limit(f"key:{k['id']}")
    db.q("UPDATE api_keys SET uses=uses+1, last_used_at=now() WHERE id=%s", k["id"])
    return k


# ---------------- audit ----------------

@router.get("/api/audit")
def audit_log(limit: int = 100):
    return db.q("SELECT id, at, action, target, detail, ip FROM audit_log ORDER BY at DESC LIMIT %s", min(limit, 500))
