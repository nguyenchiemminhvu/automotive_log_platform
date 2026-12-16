import asyncio, csv, hashlib, io, json, os, secrets, shutil, uuid
from pathlib import Path
from datetime import datetime, timezone, timedelta
from typing import Optional
from fastapi import FastAPI, HTTPException, UploadFile, File, Form, BackgroundTasks, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from .config import DATA_DIR,CORS_ORIGINS,RETENTION_DAYS,MAX_FILE_BYTES
from .db import connect,init_db
from .parsers import detect_format
from .processing import index_file,extract_profile,match_record,now
from .guided import build_guided_matcher

app=FastAPI(title="Automotive Log Workbench API",version="0.1.0")
app.add_middleware(CORSMiddleware,allow_origins=CORS_ORIGINS,allow_credentials=True,allow_methods=["*"],allow_headers=["*"])

class SessionIn(BaseModel): name:str="New analysis session"; description:str=""
class SessionPatch(BaseModel): name:Optional[str]=None; description:Optional[str]=None; layout:Optional[dict]=None
class UploadStart(BaseModel): name:str; size_bytes:int=Field(ge=0); format:Optional[str]=None
class PreviewIn(BaseModel): regex:str=""; flags:str=""; file_ids:list[str]=Field(default_factory=list); limit:int=100; matcher_config:Optional[dict]=None
class ProfileIn(PreviewIn): name:str="Pattern"; timestamp_field:str=""
class MatcherCompileIn(BaseModel): matcher_config:dict
class PatternIn(BaseModel): name:str; regex:str=""; flags:str=""; config:Optional[dict]=None
class AnnotationIn(BaseModel): timestamp:str=""; profile_id:str=""; record_id:Optional[int]=None; note:str

@app.on_event("startup")
async def startup():
    init_db(); asyncio.create_task(cleanup_loop())

async def cleanup_loop():
    while True:
        try:
            cutoff=(datetime.now(timezone.utc)-timedelta(days=RETENTION_DAYS)).isoformat()
            with connect() as con:
                old=con.execute("SELECT id FROM sessions WHERE last_activity<?",(cutoff,)).fetchall()
                for s in old:
                    files=con.execute("SELECT path FROM files WHERE session_id=?",(s["id"],)).fetchall()
                    for f in files:
                        try: Path(f["path"]).unlink(missing_ok=True)
                        except OSError: pass
                    con.execute("DELETE FROM sessions WHERE id=?",(s["id"],))
        except Exception: pass
        await asyncio.sleep(3600)

def audit(session_id,action,details=None):
    with connect() as con: con.execute("INSERT INTO audit(session_id,action,details_json,created_at) VALUES(?,?,?,?)",(session_id,action,json.dumps(details or {}),now()))

def session_or_404(sid):
    with connect() as con: row=con.execute("SELECT * FROM sessions WHERE id=?",(sid,)).fetchone()
    if not row: raise HTTPException(404,"Session not found")
    return dict(row)

def validate_file_selection(sid: str, file_ids: list[str]) -> list[str]:
    """Validate that selected source logs belong to this session and are indexed.

    An empty list intentionally retains the API's backward-compatible meaning:
    analyze all indexed files in the session. The web UI always sends one file ID
    for each analysis window.
    """
    selected = list(dict.fromkeys(file_ids or []))
    if not selected:
        return []
    placeholders = ",".join("?" for _ in selected)
    with connect() as con:
        rows = con.execute(
            f"SELECT id, status FROM files WHERE session_id=? AND id IN ({placeholders})",
            [sid, *selected],
        ).fetchall()
    by_id = {row["id"]: row["status"] for row in rows}
    if len(by_id) != len(selected):
        # Do not reveal whether a missing ID belongs to another session.
        raise HTTPException(404, "One or more selected log files were not found in this session")
    not_ready = [file_id for file_id in selected if by_id[file_id] != "ready"]
    if not_ready:
        raise HTTPException(409, "Selected log file is not indexed yet. Wait until its status is ready.")
    return selected

@app.get("/api/health")
def health(): return {"status":"ok","service":"automotive-log-workbench"}

@app.post("/api/sessions")
def create_session(body:SessionIn):
    sid=str(uuid.uuid4()); t=now()
    with connect() as con: con.execute("INSERT INTO sessions(id,name,description,created_at,updated_at,last_activity) VALUES(?,?,?,?,?,?)",(sid,body.name,body.description,t,t,t))
    audit(sid,"session.created")
    return session_or_404(sid)

@app.get("/api/sessions")
def list_sessions():
    with connect() as con: rows=con.execute("SELECT * FROM sessions ORDER BY last_activity DESC").fetchall()
    return [dict(x) for x in rows]

@app.delete("/api/sessions/{sid}")
def delete_session(sid:str):
    """Permanently delete a session, its database rows, and its uploaded files."""
    # Read the session and file count before deleting. Foreign-key cascades remove
    # all child rows (files/records/profiles/extracted rows/patterns/shares/etc.).
    with connect() as con:
        row=con.execute("SELECT id FROM sessions WHERE id=?",(sid,)).fetchone()
        if not row:
            raise HTTPException(404,"Session not found")
        file_count=con.execute("SELECT count(*) FROM files WHERE session_id=?",(sid,)).fetchone()[0]
        con.execute("DELETE FROM sessions WHERE id=?",(sid,))

    # Each session has a dedicated DATA_DIR/<session-id> directory. Never follow
    # a symlink or allow a path outside DATA_DIR to be removed.
    session_dir=DATA_DIR / sid
    cleanup_warning=None
    try:
        if session_dir.is_symlink():
            session_dir.unlink(missing_ok=True)
        elif session_dir.exists():
            data_root=DATA_DIR.resolve()
            resolved_dir=session_dir.resolve()
            if resolved_dir.parent != data_root:
                raise OSError("Session storage path is outside the configured data directory")
            shutil.rmtree(resolved_dir)
    except OSError as exc:
        # The session is already deleted from the database. Report the storage
        # cleanup issue explicitly so an operator can remove any orphaned files.
        cleanup_warning=str(exc)

    response={"deleted":True,"session_id":sid,"files_deleted":file_count,"storage_cleanup":"completed" if cleanup_warning is None else "incomplete"}
    if cleanup_warning is not None:
        response["warning"]=cleanup_warning
    return response


@app.get("/api/sessions/{sid}")
def get_session(sid:str):
    s=session_or_404(sid)
    with connect() as con:
        s["files"]=[dict(x) for x in con.execute("SELECT * FROM files WHERE session_id=? ORDER BY uploaded_at DESC",(sid,))]
        s["profiles"]=[dict(x) for x in con.execute("SELECT * FROM profiles WHERE session_id=? ORDER BY created_at DESC",(sid,))]
        s["patterns"]=[dict(x) for x in con.execute("SELECT * FROM patterns WHERE session_id=? ORDER BY name",(sid,))]
        s["annotations"]=[dict(x) for x in con.execute("SELECT * FROM annotations WHERE session_id=? ORDER BY created_at DESC",(sid,))]
    return s

@app.patch("/api/sessions/{sid}")
def patch_session(sid:str,body:SessionPatch):
    session_or_404(sid); sets=[]; vals=[]
    for key,val in [("name",body.name),("description",body.description),("layout_json",json.dumps(body.layout) if body.layout is not None else None)]:
        if val is not None:
            if key == "name":
                val = val.strip()
                if not val:
                    raise HTTPException(400,"Session name cannot be empty")
                if len(val) > 160:
                    raise HTTPException(400,"Session name must be 160 characters or fewer")
            sets.append(f"{key}=?")
            vals.append(val)
    if sets:
        sets += ["updated_at=?","last_activity=?"]; vals += [now(),now(),sid]
        with connect() as con: con.execute(f"UPDATE sessions SET {','.join(sets)} WHERE id=?",vals)
    audit(sid,"session.updated")
    return session_or_404(sid)

@app.post("/api/sessions/{sid}/uploads/start")
def start_upload(sid:str,body:UploadStart):
    session_or_404(sid)
    if body.size_bytes>MAX_FILE_BYTES: raise HTTPException(413,"File exceeds configured upload limit")
    uid=str(uuid.uuid4()); target_dir=DATA_DIR/sid; target_dir.mkdir(parents=True,exist_ok=True)
    tmp=target_dir/(uid+".upload"); tmp.touch()
    fmt=(body.format or "").upper()
    with connect() as con:
        con.execute("INSERT INTO files(id,session_id,name,path,format,size_bytes,uploaded_at,status) VALUES(?,?,?,?,?,?,?,?)",(uid,sid,body.name,str(tmp),fmt or "AUTO",body.size_bytes,now(),"uploading"))
    return {"upload_id":uid,"chunk_size":8*1024*1024}

@app.put("/api/uploads/{uid}/chunk")
async def upload_chunk(uid:str,offset:int=Query(ge=0),chunk:UploadFile=File(...)):
    with connect() as con: row=con.execute("SELECT * FROM files WHERE id=?",(uid,)).fetchone()
    if not row: raise HTTPException(404,"Upload not found")
    path=Path(row["path"])
    if path.stat().st_size!=offset: raise HTTPException(409,f"Expected offset {path.stat().st_size}")
    written=0
    with path.open("ab") as out:
        while data:=await chunk.read(1024*1024):
            written+=len(data)
            if path.stat().st_size+written>row["size_bytes"]: raise HTTPException(413,"Chunk exceeds declared size")
            out.write(data)
    return {"received":written,"next_offset":offset+written}

@app.post("/api/uploads/{uid}/complete")
def complete_upload(uid:str,background:BackgroundTasks,format_override:Optional[str]=Form(None)):
    with connect() as con: row=con.execute("SELECT * FROM files WHERE id=?",(uid,)).fetchone()
    if not row: raise HTTPException(404,"Upload not found")
    path=Path(row["path"])
    if path.stat().st_size!=row["size_bytes"]: raise HTTPException(409,"Upload is incomplete")
    with path.open("rb") as f: first=f.read(64)
    # "AUTO" is a sentinel saved by uploads that did not choose a manual format.
    # It must trigger content/extension detection, not be treated as a real format.
    requested_format=(format_override or row["format"] or "").strip().upper()
    fmt=detect_format(row["name"],first) if requested_format in ("", "AUTO") else requested_format
    if fmt not in {"DLT","PCAP","CSV","TEXT"}:
        raise HTTPException(400,f"Unsupported format '{fmt}'. Supported formats: DLT, PCAP, CSV, TEXT")
    with connect() as con: con.execute("UPDATE files SET format=?,status='queued' WHERE id=?",(fmt,uid))
    background.add_task(index_file,uid)
    return {"file_id":uid,"format":fmt,"status":"queued"}

@app.post("/api/matcher/compile")
def compile_matcher(body: MatcherCompileIn):
    """Return the exact Python regex generated from Guided Matching UI rules."""
    try:
        regex, flags = resolve_matcher("", "", body.matcher_config)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"regex": regex, "flags": flags}


def resolve_matcher(regex: str, flags: str, matcher_config: Optional[dict]):
    """Resolve either structured guided rules or an advanced regex."""
    if matcher_config is not None:
        if matcher_config.get("mode") != "guided":
            raise ValueError("Unsupported matcher configuration mode")
        return build_guided_matcher(matcher_config)
    if not regex or not regex.strip():
        raise ValueError("Enter a regular expression or configure guided matching")
    return regex, flags


@app.post("/api/sessions/{sid}/profiles/preview")
def preview(sid:str,body:PreviewIn):
    session_or_404(sid)
    file_ids = validate_file_selection(sid, body.file_ids)
    try:
        import re
        regex, regex_flags = resolve_matcher(body.regex, body.flags, body.matcher_config)
        flags=(re.I if 'i' in regex_flags.lower() else 0)|(re.M if 'm' in regex_flags.lower() else 0)|(re.S if 's' in regex_flags.lower() else 0)
        rx=re.compile(regex,flags)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except re.error as exc:
        raise HTTPException(400,f"Invalid regex: {exc}")
    with connect() as con:
        if file_ids:
            marks=','.join('?'*len(file_ids)); rows=con.execute(f"SELECT id,file_id,line_no,text FROM records WHERE file_id IN ({marks}) ORDER BY id LIMIT 5000",file_ids).fetchall()
        else: rows=con.execute("SELECT r.id,r.file_id,r.line_no,r.text FROM records r JOIN files f ON f.id=r.file_id WHERE f.session_id=? ORDER BY r.id LIMIT 5000",(sid,)).fetchall()
    matches=[]
    for r in rows:
        data=match_record(rx,r["text"])
        if data is not None:
            matches.append({"record_id":r["id"],"file_id":r["file_id"],"line_no":r["line_no"],"text":r["text"][:3000],"values":data})
            if len(matches)>=max(1,min(body.limit,500)): break
    return {"scanned":len(rows),"match_count_preview":len(matches),"matches":matches}

@app.post("/api/sessions/{sid}/profiles")
def create_profile(sid:str,body:ProfileIn,background:BackgroundTasks):
    session_or_404(sid)
    file_ids = validate_file_selection(sid, body.file_ids)
    try:
        regex, regex_flags = resolve_matcher(body.regex, body.flags, body.matcher_config)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    pid=str(uuid.uuid4()); t=now()
    with connect() as con: con.execute("INSERT INTO profiles(id,session_id,name,regex,flags,file_ids_json,timestamp_field,created_at) VALUES(?,?,?,?,?,?,?,?)",(pid,sid,body.name,regex,regex_flags,json.dumps(file_ids),body.timestamp_field,t))
    background.add_task(extract_profile,pid); audit(sid,"profile.created",{"profile_id":pid,"name":body.name})
    return {"id":pid,"status":"pending"}

@app.get("/api/profiles/{pid}")
def get_profile(pid:str):
    with connect() as con: p=con.execute("SELECT * FROM profiles WHERE id=?",(pid,)).fetchone()
    if not p: raise HTTPException(404,"Profile not found")
    d=dict(p); d["fields"]=json.loads(d.pop("fields_json") or "[]"); d["file_ids"]=json.loads(d.pop("file_ids_json") or "[]"); return d

@app.get("/api/profiles/{pid}/fields")
def profile_fields(pid:str): return get_profile(pid)["fields"]

@app.get("/api/profiles/{pid}/geo")
def profile_geo(
    pid: str,
    lat_field: str,
    lon_field: str,
    altitude_field: str = "",
    time_field: str = "",
    limit: int = 5000,
):
    """Return a bounded, order-preserving sample of valid GPS coordinates.

    The query streams SQLite rows in batches so a multi-GB log does not require
    loading every extracted coordinate into application memory.
    """
    profile = get_profile(pid)
    if profile["status"] != "ready":
        raise HTTPException(409, "Profile is not ready")

    fields = set(profile["fields"])
    if lat_field not in fields or lon_field not in fields:
        raise HTTPException(400, "Latitude and longitude fields must exist in this profile")
    if lat_field == lon_field:
        raise HTTPException(400, "Latitude and longitude must be different fields")
    if altitude_field and altitude_field not in fields:
        raise HTTPException(400, "Unknown altitude field")
    if time_field and time_field not in fields:
        raise HTTPException(400, "Unknown time field")

    limit = max(2, min(limit, 10000))
    lat_path = '$.' + json.dumps(lat_field, ensure_ascii=False)
    lon_path = '$.' + json.dumps(lon_field, ensure_ascii=False)
    altitude_path = '$.' + json.dumps(altitude_field, ensure_ascii=False) if altitude_field else None
    time_path = '$.' + json.dumps(time_field, ensure_ascii=False) if time_field else None

    # Require JSON numeric values and geographical ranges; malformed/missing
    # captures are excluded instead of being plotted at (0, 0).
    where = """
        profile_id=?
        AND json_type(data_json, ?) IN ('integer','real')
        AND json_type(data_json, ?) IN ('integer','real')
        AND CAST(json_extract(data_json, ?) AS REAL) BETWEEN -90 AND 90
        AND CAST(json_extract(data_json, ?) AS REAL) BETWEEN -180 AND 180
    """
    where_args = [pid, lat_path, lon_path, lat_path, lon_path]

    with connect() as con:
        total = con.execute(
            f"SELECT count(*) FROM extracted WHERE {where}", where_args
        ).fetchone()[0]

        if total == 0:
            return {"total": 0, "returned": 0, "sampled": False, "points": []}

        select_cols = [
            "id", "record_id", "line_no",
            "CAST(json_extract(data_json, ?) AS REAL) AS lat",
            "CAST(json_extract(data_json, ?) AS REAL) AS lon",
        ]
        select_args = [lat_path, lon_path]
        if altitude_path:
            select_cols.append("CASE WHEN json_type(data_json, ?) IN ('integer','real') THEN CAST(json_extract(data_json, ?) AS REAL) END AS altitude")
            select_args.extend([altitude_path, altitude_path])
        else:
            select_cols.append("NULL AS altitude")
        if time_path:
            select_cols.append("json_extract(data_json, ?) AS timestamp")
            select_args.append(time_path)
        else:
            select_cols.append("NULL AS timestamp")

        order = "id ASC"
        order_args = []
        if time_path:
            order = "CASE WHEN json_type(data_json, ?) IN ('integer','real') THEN CAST(json_extract(data_json, ?) AS REAL) ELSE CAST(json_extract(data_json, ?) AS TEXT) END ASC, id ASC"
            order_args = [time_path, time_path, time_path]

        cursor = con.execute(
            f"SELECT {', '.join(select_cols)} FROM extracted WHERE {where} ORDER BY {order}",
            select_args + where_args + order_args,
        )
        sampled = total > limit
        if sampled:
            target_indices = {
                round(i * (total - 1) / (limit - 1)) for i in range(limit)
            }
        else:
            target_indices = None

        points = []
        row_index = 0
        while batch := cursor.fetchmany(1000):
            for row in batch:
                if target_indices is None or row_index in target_indices:
                    points.append({
                        "id": row["id"],
                        "record_id": row["record_id"],
                        "line_no": row["line_no"],
                        "lat": row["lat"],
                        "lon": row["lon"],
                        "altitude": row["altitude"],
                        "timestamp": row["timestamp"],
                    })
                row_index += 1

    return {"total": total, "returned": len(points), "sampled": sampled, "points": points}


@app.get("/api/profiles/{pid}/records")
def profile_records(pid:str,offset:int=0,limit:int=100,sort_field:str="",direction:str="asc",contains:str=""):
    p=get_profile(pid)
    if p["status"]!="ready": return {"status":p["status"],"records":[],"total":p["match_count"]}
    limit=max(1,min(limit,2000)); offset=max(0,offset)
    direction="DESC" if direction.lower()=="desc" else "ASC"
    with connect() as con:
        where="e.profile_id=?"; args=[pid]
        if contains: where+=" AND e.data_json LIKE ?"; args.append('%'+contains+'%')
        base="FROM extracted e JOIN records r ON r.id=e.record_id"
        order="e.id ASC"
        if sort_field:
            fields=p["fields"]
            if sort_field not in fields: raise HTTPException(400,"Unknown sort field")
            path='$.'+json.dumps(sort_field,ensure_ascii=False)
            order=f"CASE WHEN json_type(e.data_json,?) IN ('integer','real') THEN CAST(json_extract(e.data_json,?) AS REAL) ELSE json_extract(e.data_json,?) END {direction}, e.id ASC"
            rows=con.execute(f"SELECT e.id,e.record_id,e.file_id,e.line_no,e.data_json,e.event,r.text {base} WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",args+[path,path,path,limit,offset]).fetchall()
        else: rows=con.execute(f"SELECT e.id,e.record_id,e.file_id,e.line_no,e.data_json,e.event,r.text {base} WHERE {where} ORDER BY e.id LIMIT ? OFFSET ?",args+[limit,offset]).fetchall()
        total=con.execute(f"SELECT count(*) FROM extracted e WHERE {where}",args).fetchone()[0]
    return {"status":"ready","total":total,"offset":offset,"limit":limit,"records":[{**dict(r),"values":json.loads(r["data_json"])} for r in rows]}

@app.get("/api/profiles/{pid}/export")
def export_profile(pid:str,format:str="csv"):
    p=get_profile(pid)
    if p["status"]!="ready": raise HTTPException(409,"Profile is not ready")
    fmt=format.lower()
    if fmt not in ("csv","json"): raise HTTPException(400,"format must be csv or json")
    def stream():
        with connect() as con:
            cur=con.execute("SELECT file_id,line_no,record_id,data_json FROM extracted WHERE profile_id=? ORDER BY id",(pid,))
            if fmt=="json":
                yield b"["; first=True
                while rows:=cur.fetchmany(1000):
                    for r in rows:
                        obj={"file_id":r[0],"line_no":r[1],"record_id":r[2],**json.loads(r[3])}
                        if not first: yield b"," 
                        yield json.dumps(obj,ensure_ascii=False).encode(); first=False
                yield b"]"
            else:
                buf=io.StringIO(); fields=["file_id","line_no","record_id"]+p["fields"]
                w=csv.DictWriter(buf,fieldnames=fields); w.writeheader(); yield buf.getvalue().encode(); buf.seek(0); buf.truncate(0)
                while rows:=cur.fetchmany(1000):
                    for r in rows:
                        obj={"file_id":r[0],"line_no":r[1],"record_id":r[2],**json.loads(r[3])}
                        w.writerow({k:json.dumps(obj.get(k),ensure_ascii=False) if isinstance(obj.get(k),(list,dict)) else obj.get(k,"") for k in fields})
                    yield buf.getvalue().encode(); buf.seek(0); buf.truncate(0)
    return StreamingResponse(stream(),media_type="application/json" if fmt=="json" else "text/csv",headers={"Content-Disposition":f'attachment; filename="profile-{pid}.{fmt}"'})

@app.post("/api/sessions/{sid}/patterns")
def save_pattern(sid:str,body:PatternIn):
    session_or_404(sid); pid=str(uuid.uuid4())
    regex, flags = body.regex, body.flags
    config = body.config or {}
    if config.get("mode") == "guided":
        try:
            regex, flags = build_guided_matcher(config)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
    elif not regex.strip():
        raise HTTPException(400, "A regex is required for an advanced pattern")
    with connect() as con: con.execute("INSERT INTO patterns(id,session_id,name,regex,flags,config_json,created_at) VALUES(?,?,?,?,?,?,?)",(pid,sid,body.name,regex,flags,json.dumps(config),now()))
    return {"id":pid,"name":body.name}

@app.delete("/api/patterns/{pid}")
def delete_pattern(pid:str):
    with connect() as con: con.execute("DELETE FROM patterns WHERE id=?",(pid,))
    return {"deleted":True}

@app.post("/api/sessions/{sid}/bookmarks")
def add_annotation(sid:str,body:AnnotationIn):
    session_or_404(sid); aid=str(uuid.uuid4())
    with connect() as con: con.execute("INSERT INTO annotations(id,session_id,timestamp,profile_id,record_id,note,created_at) VALUES(?,?,?,?,?,?,?)",(aid,sid,body.timestamp,body.profile_id,body.record_id,body.note,now()))
    audit(sid,"annotation.created",{"annotation_id":aid})
    return {"id":aid}

@app.get("/api/sessions/{sid}/audit")
def get_audit(sid:str):
    session_or_404(sid)
    with connect() as con: rows=con.execute("SELECT * FROM audit WHERE session_id=? ORDER BY id DESC LIMIT 500",(sid,)).fetchall()
    return [dict(x) for x in rows]

@app.post("/api/sessions/{sid}/shares")
def create_share(sid:str,permission:str="view"):
    session_or_404(sid)
    if permission!="view": raise HTTPException(400,"Only view permission is enabled in this build")
    token=secrets.token_urlsafe(36); hid=str(uuid.uuid4())
    with connect() as con: con.execute("INSERT INTO shares(id,session_id,token_hash,permission,created_at) VALUES(?,?,?,?,?)",(hid,sid,hashlib.sha256(token.encode()).hexdigest(),permission,now()))
    return {"id":hid,"token":token,"permission":permission}

@app.get("/api/share/{token}")
def resolve_share(token:str):
    digest=hashlib.sha256(token.encode()).hexdigest()
    with connect() as con: row=con.execute("SELECT session_id,permission FROM shares WHERE token_hash=? AND revoked=0",(digest,)).fetchone()
    if not row: raise HTTPException(404,"Share link not found or revoked")
    return get_session(row["session_id"])

@app.delete("/api/shares/{share_id}")
def revoke_share(share_id:str):
    with connect() as con: con.execute("UPDATE shares SET revoked=1 WHERE id=?",(share_id,))
    return {"revoked":True}
