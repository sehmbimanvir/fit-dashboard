import os
import random
import string
import hashlib
import uvicorn
from datetime import datetime, timezone, timedelta
from typing import Optional, List
from contextlib import asynccontextmanager
from fastapi import FastAPI, Header, HTTPException, Depends, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from backend.database import Database
from backend.parser import parse_activity_bytes, sha256_hex, NonActivityFitError, move_sync_file_to_incompatible, persist_fit_file, to_degrees_if_semicircles

# Environment configurations
def resolve_data_dir() -> str:
    if "FIT_DASHBOARD_DATA_DIR" in os.environ:
        return os.environ["FIT_DASHBOARD_DATA_DIR"]
    
    is_docker = os.environ.get("FIT_DASHBOARD_DOCKER", "").lower() in ("1", "true")
    if is_docker:
        return "/data"
        
    import platform
    home = os.path.expanduser("~")
    if platform.system() == "Darwin":
        return os.path.join(home, "Library", "Application Support", "fit-dashboard")
    elif platform.system() == "Windows":
        local_appdata = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
        return os.path.join(local_appdata, "fit-dashboard")
    else:
        return os.path.join(home, ".local", "share", "fit-dashboard")

data_dir = resolve_data_dir()
os.makedirs(data_dir, exist_ok=True)
fit_files_dir = os.path.join(data_dir, "fit-files")
os.makedirs(fit_files_dir, exist_ok=True)

db_path = os.environ.get("FIT_DASHBOARD_DB") or os.path.join(data_dir, "fit-dashboard.duckdb")

db: Database = None  # type: ignore

@asynccontextmanager
async def lifespan(app: FastAPI):
    global db
    db = Database(db_path)
    yield
    if db and db.conn:
        try:
            db.conn.close()
        except Exception:
            pass

app = FastAPI(title="FitDashboard API", version="0.4.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Argon2 Password Hasher
from argon2 import PasswordHasher
ph = PasswordHasher()

def hash_password(password: str) -> str:
    return ph.hash(password)

def verify_password(password: str, hash_str: str) -> bool:
    try:
        ph.verify(hash_str, password)
        return True
    except Exception:
        return False

# Session Helper
def parse_ttl_seconds(ttl_str: str) -> int:
    ttl_str = ttl_str.strip().lower()
    if not ttl_str:
        return 72 * 3600
    try:
        import re
        m = re.match(r"^(\d+)([shmd])$", ttl_str)
        if m:
            val = int(m.group(1))
            unit = m.group(2)
            if unit == 's':
                return val
            elif unit == 'm':
                return val * 60
            elif unit == 'h':
                return val * 3600
            elif unit == 'd':
                return val * 86400
    except Exception:
        pass
    return 72 * 3600

ttl_str = os.environ.get("FIT_DASHBOARD_SESSION_TTL", "72h")
ttl_seconds = parse_ttl_seconds(ttl_str)

def create_session(db_conn: Database) -> str:
    db_conn.purge_expired_sessions()
    
    # 64 char alphanumeric token
    chars = string.ascii_letters + string.digits
    token = "".join(random.choice(chars) for _ in range(64))
    
    expiry = (datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)).isoformat()
    db_conn.insert_session(token, expiry)
    return token

# Throttle Helpers
def check_unlock_throttle(db_conn: Database):
    until_str = db_conn.get_setting("auth.unlock.block_until_utc")
    if until_str:
        try:
            until_dt = datetime.fromisoformat(until_str)
            if until_dt.tzinfo is None:
                until_dt = until_dt.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) < until_dt:
                wait_sec = max(1, int((until_dt - datetime.now(timezone.utc)).total_seconds()))
                raise HTTPException(status_code=429, detail=f"Unlock temporarily blocked. Wait {wait_sec}s.")
        except HTTPException:
            raise
        except Exception:
            pass

def register_unlock_failure(db_conn: Database) -> bool:
    prev_str = db_conn.get_setting("auth.unlock.failed_count")
    try:
        prev = int(prev_str) if prev_str else 0
    except Exception:
        prev = 0
    next_val = prev + 1
    db_conn.set_setting("auth.unlock.failed_count", str(next_val))
    if next_val % 5 == 0:
        block_until = (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat()
        db_conn.set_setting("auth.unlock.block_until_utc", block_until)
        return True
    return False

def clear_unlock_throttle(db_conn: Database):
    db_conn.delete_setting("auth.unlock.failed_count")
    db_conn.delete_setting("auth.unlock.block_until_utc")

# Dependency for Session Verification
def get_session_token(x_session: Optional[str] = Header(None, alias="X-Session")) -> str:
    if not x_session:
        raise HTTPException(status_code=401, detail="X-Session header missing")
    if not db.session_valid(x_session):
        raise HTTPException(status_code=401, detail="Invalid session token")
    return x_session

# Request schemas
class OnboardPayload(BaseModel):
    username: str
    password: str

class UnlockPayload(BaseModel):
    password: str

class RenamePayload(BaseModel):
    name: str

class VerifySupporterPayload(BaseModel):
    code: str

class SupporterStatusPayload(BaseModel):
    active: bool

# Endpoints
@app.get("/api/status")
def status():
    has_usr = db.has_user()
    return {"needs_onboarding": not has_usr}

@app.post("/api/onboard")
def onboard(payload: OnboardPayload):
    if db.has_user():
        raise HTTPException(status_code=409, detail="User already exists")
    
    hash_str = hash_password(payload.password)
    db.create_user(payload.username, hash_str)
    token = create_session(db)
    return {"token": token}

@app.post("/api/unlock")
def unlock(payload: UnlockPayload):
    check_unlock_throttle(db)
    
    hash_str = db.get_password_hash()
    if not hash_str:
        raise HTTPException(status_code=404, detail="User not found")
        
    if not verify_password(payload.password, hash_str):
        blocked = register_unlock_failure(db)
        if blocked:
            raise HTTPException(status_code=429, detail="Too many unlock failures. Blocked for 30 seconds.")
        raise HTTPException(status_code=401, detail="Invalid password")
        
    clear_unlock_throttle(db)
    token = create_session(db)
    return {"token": token}

@app.post("/api/logout")
def logout(token: str = Depends(get_session_token)):
    db.delete_session(token)
    return {}

@app.post("/api/import-fit")
async def import_fit(
    file: UploadFile = File(...),
    token: str = Depends(get_session_token)
):
    try:
        content = await file.read()
    except Exception:
        raise HTTPException(status_code=400, detail="failed reading upload bytes")
        
    file_hash = sha256_hex(content)
    
    # Blacklist check
    if db.is_hash_blacklisted(file_hash):
        return {"status": "skipped"}
        
    # Already imported check
    if db.is_file_imported(file_hash):
        return {"status": "duplicate"}
        
    try:
        parsed = parse_activity_bytes(file.filename or "activity.fit", content)
    except NonActivityFitError as e:
        # Blacklist non-activity fit files
        db.add_blacklisted_hash(file_hash)
        return {"status": "skipped"}
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"parse failed: {e}")
        
    # Always clear blacklist for this hash on manual import
    db.remove_blacklisted_hash(parsed["file_hash"])
    
    # Check duplicate times
    if db.is_file_imported(parsed["file_hash"]):
        return {"status": "duplicate"}
        
    if db.activity_exists_with_exact_times(parsed["start_ts_utc"], parsed["end_ts_utc"]):
        return {"status": "duplicate"}
        
    # Insert to DB
    try:
        act_id = db.insert_activity(parsed)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"failed inserting activity: {e}")
        
    # Persist file
    try:
        persist_fit_file(fit_files_dir, file.filename or "activity.fit", content, parsed["file_hash"])
    except Exception as e:
        # Rollback insert
        db.delete_activity(act_id)
        raise HTTPException(status_code=500, detail=f"failed storing file: {e}")
        
    return {"status": "ok", "activity_id": act_id}

def make_serializable(val):
    if isinstance(val, datetime):
        return val.isoformat()
    if isinstance(val, bytes):
        return val.hex()
    if isinstance(val, (list, tuple)):
        return [make_serializable(x) for x in val]
    if isinstance(val, dict):
        return {k: make_serializable(v) for k, v in val.items()}
    return val

@app.get("/api/activities")
def list_activities(token: str = Depends(get_session_token)):
    return db.list_activities()

@app.get("/api/fit-to-json")
def fit_to_json(file_name: str):
    safe_file_name = os.path.basename(file_name)
    fpath = os.path.join(fit_files_dir, safe_file_name)
    if not os.path.exists(fpath) or not os.path.isfile(fpath):
        raise HTTPException(status_code=404, detail="File not found")
        
    ext = safe_file_name.split('.')[-1].lower() if '.' in safe_file_name else ""
    if ext != "fit":
        raise HTTPException(status_code=400, detail="Only FIT files are supported by this endpoint")
        
    try:
        import fitparse
        fitfile = fitparse.FitFile(fpath)
        
        def map_unknowns(msg_name: str, fields_dict: dict) -> tuple[str, dict]:
            mapped_name = msg_name
            if msg_name == "unknown_216":
                mapped_name = "hr_zone_times"
                
            mapped_fields = {}
            for k, v in fields_dict.items():
                new_k = k
                if mapped_name == "hr_zone_times":
                    if k == "unknown_0":
                        new_k = "record_type"
                    elif k == "unknown_1":
                        new_k = "index"
                    elif k == "unknown_2":
                        new_k = "zone_durations_ms"
                    elif k == "unknown_6":
                        new_k = "zone_low_bounds_bpm"
                    elif k == "unknown_11":
                        new_k = "max_hr_bpm"
                    elif k == "unknown_12":
                        new_k = "resting_hr_bpm"
                    elif k == "unknown_253":
                        new_k = "timestamp"
                elif msg_name == "session":
                    if k == "unknown_193":
                        new_k = "anaerobic_training_effect"
                    elif k == "unknown_168":
                        new_k = "activity_uuid_hash"
                mapped_fields[new_k] = v
            return mapped_name, mapped_fields

        messages = []
        for message in fitfile.messages:
            if message.name == "record":
                continue
            fields_dict = {}
            for field in message.fields:
                if field.value is not None:
                    val = field.value
                    if field.name in ("position_lat", "position_long"):
                        val = to_degrees_if_semicircles(val)
                    fields_dict[field.name] = make_serializable(val)
            
            mapped_name, mapped_fields = map_unknowns(message.name, fields_dict)
            messages.append({
                "name": mapped_name,
                "fields": mapped_fields
            })
            
        return {
            "file_name": safe_file_name,
            "messages": messages
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to parse FIT file: {str(e)}")

@app.get("/api/overview")
def overview(token: str = Depends(get_session_token)):
    return db.overview()

@app.get("/api/activities/running/stats")
def running_stats():
    return db.get_lifetime_running_stats()

@app.get("/api/activities/exists")
@app.get("/api/activites/exists")
def check_activity_exists(start_time: str):
    try:
        exists = db.check_activity_exists_by_minute(start_time)
        return {"exists": exists}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.get("/api/records/{id}")
def records(id: int, resolution_ms: int = 10000, token: str = Depends(get_session_token)):
    return db.records_downsampled(id, resolution_ms)

@app.patch("/api/activities/{id}")
def rename_activity(id: int, payload: RenamePayload, token: str = Depends(get_session_token)):
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Empty name")
    changed = db.rename_activity(id, name)
    if not changed:
        raise HTTPException(status_code=404, detail="Activity not found")
    return {}

@app.delete("/api/activities/{id}")
def delete_activity(id: int, token: str = Depends(get_session_token)):
    file_hash = db.get_activity_hash(id)
    changed = db.delete_activity(id)
    if not changed:
        raise HTTPException(status_code=404, detail="Activity not found")
    if file_hash:
        db.add_blacklisted_hash(file_hash)
    return {}

@app.post("/api/sync-fit-files")
def sync_fit_files(token: str = Depends(get_session_token)):
    summary = {
        "scanned": 0,
        "imported": 0,
        "duplicates": 0,
        "blacklisted": 0,
        "skipped": 0,
        "failed": 0
    }
    imported_since_checkpoint = 0
    
    try:
        files = os.listdir(fit_files_dir)
    except Exception:
        raise HTTPException(status_code=500, detail="Failed reading fit files directory")
        
    for fname in files:
        fpath = os.path.join(fit_files_dir, fname)
        if not os.path.isfile(fpath):
            continue
            
        ext = fname.split('.')[-1].lower() if '.' in fname else ""
        if ext not in ("fit", "tcx", "gpx"):
            continue
            
        summary["scanned"] += 1
        
        try:
            with open(fpath, 'rb') as f:
                content = f.read()
        except Exception:
            summary["failed"] += 1
            continue
            
        file_hash = sha256_hex(content)
        
        # Blacklist check
        if db.is_hash_blacklisted(file_hash):
            summary["blacklisted"] += 1
            continue
            
        # Already imported check
        if db.is_file_imported(file_hash):
            summary["duplicates"] += 1
            continue
            
        try:
            parsed = parse_activity_bytes(fname, content)
        except NonActivityFitError:
            db.add_blacklisted_hash(file_hash)
            if ext == "fit":
                try:
                    move_sync_file_to_incompatible(fit_files_dir, fpath, file_hash)
                except Exception:
                    pass
            summary["skipped"] += 1
            continue
        except Exception:
            if ext == "fit":
                try:
                    move_sync_file_to_incompatible(fit_files_dir, fpath, file_hash)
                    summary["skipped"] += 1
                except Exception:
                    summary["failed"] += 1
            else:
                summary["failed"] += 1
            continue
            
        # Double check exact times
        if db.activity_exists_with_exact_times(parsed["start_ts_utc"], parsed["end_ts_utc"]):
            summary["duplicates"] += 1
            continue
            
        try:
            db.insert_activity(parsed)
            summary["imported"] += 1
            imported_since_checkpoint += 1
            if imported_since_checkpoint >= 10:
                db.flush_wal_to_disk()
                imported_since_checkpoint = 0
        except Exception:
            summary["failed"] += 1
            
    if imported_since_checkpoint > 0:
        db.flush_wal_to_disk()
        
    return summary

@app.get("/api/sync-fit-files/list")
def list_sync_files(token: str = Depends(get_session_token)):
    out = []
    try:
        files = os.listdir(fit_files_dir)
    except Exception:
        raise HTTPException(status_code=500, detail="Failed reading fit files directory")
        
    for fname in files:
        fpath = os.path.join(fit_files_dir, fname)
        if not os.path.isfile(fpath):
            continue
        ext = fname.split('.')[-1].lower() if '.' in fname else ""
        if ext not in ("fit", "tcx", "gpx"):
            continue
            
        try:
            with open(fpath, 'rb') as f:
                content = f.read()
        except Exception:
            continue
            
        if len(content) == 0:
            continue
            
        file_hash = sha256_hex(content)
        if db.is_hash_blacklisted(file_hash):
            continue
        if db.is_file_imported(file_hash):
            continue
            
        out.append(fpath)
        
    out.sort()
    return out

class SyncFilePayload(BaseModel):
    path: str

@app.post("/api/sync-fit-files/process")
def process_sync_file(payload: SyncFilePayload, token: str = Depends(get_session_token)):
    fpath = payload.path
    if not os.path.isfile(fpath):
        raise HTTPException(status_code=400, detail="Sync file does not exist")
        
    fname = os.path.basename(fpath)
    ext = fname.split('.')[-1].lower() if '.' in fname else ""
    if ext not in ("fit", "tcx", "gpx"):
        return {"status": "ignored", "file": fname}
        
    try:
        with open(fpath, 'rb') as f:
            content = f.read()
    except Exception:
        raise HTTPException(status_code=500, detail="Failed to read file")
        
    file_hash = sha256_hex(content)
    
    if db.is_hash_blacklisted(file_hash):
        return {"status": "blacklisted", "file": fname}
        
    if db.is_file_imported(file_hash):
        return {"status": "duplicate", "file": fname}
        
    try:
        parsed = parse_activity_bytes(fname, content)
    except NonActivityFitError:
        db.add_blacklisted_hash(file_hash)
        if ext == "fit":
            try:
                move_sync_file_to_incompatible(fit_files_dir, fpath, file_hash)
            except Exception:
                pass
        return {"status": "skipped", "file": fname}
    except Exception:
        if ext == "fit":
            try:
                move_sync_file_to_incompatible(fit_files_dir, fpath, file_hash)
                return {"status": "skipped", "file": fname}
            except Exception:
                pass
        raise HTTPException(status_code=400, detail="Parse failed")
        
    if db.activity_exists_with_exact_times(parsed["start_ts_utc"], parsed["end_ts_utc"]):
        return {"status": "duplicate", "file": fname}
        
    db.insert_activity(parsed)
    return {"status": "imported", "file": fname}

@app.get("/api/storage-info")
def get_storage_info(token: str = Depends(get_session_token)):
    return {
        "data_dir": data_dir,
        "db_path": db_path,
        "fit_files_dir": fit_files_dir
    }

@app.post("/api/blacklist/clear")
def clear_blacklisted_hashes(token: str = Depends(get_session_token)):
    removed = db.clear_blacklisted_hashes()
    return {"removed": removed}

@app.get("/api/blacklist/count")
def get_blacklisted_hash_count(token: str = Depends(get_session_token)):
    count = db.blacklisted_hash_count()
    return {"count": count}

# Supporter functions
SUPPORTER_HASH = "20268baf2f8af1792eaf2cd864c29b3b6698b4387810f39946fbccbc350bf5c3"

@app.post("/api/supporter/verify")
def verify_supporter_code(payload: VerifySupporterPayload):
    code = payload.code.strip()
    if not code:
        return False
        
    h = hashlib.sha256(code.encode("utf-8")).hexdigest()
    if h != SUPPORTER_HASH:
        return False
        
    db.set_setting("supporter_badge_active", "true")
    db.set_setting("donation_dismissed", "true")
    return True

@app.get("/api/supporter/status")
def get_supporter_status():
    val = db.get_setting("supporter_badge_active")
    return val == "true"

@app.post("/api/supporter/status")
def set_supporter_status(payload: SupporterStatusPayload):
    val_str = "true" if payload.active else "false"
    db.set_setting("supporter_badge_active", val_str)
    return payload.active

if __name__ == "__main__":
    reload = os.environ.get("FIT_DASHBOARD_RELOAD", "").lower() in ("1", "true")
    uvicorn.run("backend.main:app", host="0.0.0.0", port=8080, reload=reload)
