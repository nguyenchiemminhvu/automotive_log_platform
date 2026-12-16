import json, re, sqlite3, time
from pathlib import Path
from datetime import datetime, timezone
from .config import BATCH_SIZE, MAX_LINE_BYTES
from .db import connect
from .parsers import iter_records

def now(): return datetime.now(timezone.utc).isoformat()

def index_file(file_id: str):
    with connect() as con:
        row=con.execute("SELECT * FROM files WHERE id=?",(file_id,)).fetchone()
        if not row: return
        path=Path(row["path"]); size=row["size_bytes"]; fmt=row["format"]
        con.execute("UPDATE files SET status='indexing',progress=0,error='' WHERE id=?",(file_id,))
    batch=[]; count=0; last_update=time.monotonic()
    try:
        for text,meta in iter_records(path,fmt,MAX_LINE_BYTES):
            count+=1
            ts=str(meta.get("timestamp",meta.get("time",""))) if isinstance(meta,dict) else ""
            batch.append((file_id,count,text,ts,json.dumps(meta,ensure_ascii=False)))
            if len(batch)>=BATCH_SIZE:
                with connect() as con:
                    con.executemany("INSERT INTO records(file_id,line_no,text,timestamp,meta_json) VALUES(?,?,?,?,?)",batch)
                    progress=min(0.99, path.stat().st_size/max(1,size))
                    con.execute("UPDATE files SET indexed_records=?,progress=? WHERE id=?",(count,progress,file_id))
                batch=[]
        if batch:
            with connect() as con: con.executemany("INSERT INTO records(file_id,line_no,text,timestamp,meta_json) VALUES(?,?,?,?,?)",batch)
        with connect() as con:
            con.execute("UPDATE files SET status='ready',indexed_records=?,estimated_lines=?,progress=1 WHERE id=?",(count,count,file_id))
            con.execute("UPDATE sessions SET updated_at=?,last_activity=? WHERE id=(SELECT session_id FROM files WHERE id=?)",(now(),now(),file_id))
    except Exception as exc:
        with connect() as con: con.execute("UPDATE files SET status='error',error=?,progress=0 WHERE id=?",(str(exc),file_id))

def _parse_capture(value):
    value=value.strip()
    if len(value)>=2 and value[0] in "[{(" and value[-1] in "]})": value=value[1:-1].strip()
    if len(value)>=2 and value[0] == value[-1] and value[0] in "\"'": value=value[1:-1]
    if "," in value:
        parts=[x.strip() for x in value.split(",") if x.strip()]
        if parts:
            try: return [float(x) for x in parts]
            except ValueError: return parts
    try:
        n=float(value)
        return int(n) if n.is_integer() else n
    except ValueError: return value

def match_record(rx, text):
    m=rx.search(text)
    if not m: return None
    data={}
    if m.groupdict():
        for k,v in m.groupdict().items():
            if v is not None: data[k]=_parse_capture(v)
    # Named captures already have a stable field name. Only expose positional
    # aliases for genuinely unnamed groups, avoiding duplicate group_1 columns.
    named_indexes=set(m.re.groupindex.values())
    for i,v in enumerate(m.groups(),1):
        if v is not None and i not in named_indexes: data[f"group_{i}"]=_parse_capture(v)
    if not data: data["event"]=1
    return data

def extract_profile(profile_id: str):
    with connect() as con:
        p=con.execute("SELECT * FROM profiles WHERE id=?",(profile_id,)).fetchone()
        if not p:return
        con.execute("UPDATE profiles SET status='running',error='' WHERE id=?",(profile_id,))
        file_ids=json.loads(p["file_ids_json"] or "[]")
    flags=0
    for c in p["flags"]:
        flags |= {"i":re.I,"m":re.M,"s":re.S}.get(c.lower(),0)
    try:
        rx=re.compile(p["regex"],flags); total=0; fields=set(); batch=[]
        with connect() as con:
            con.execute("DELETE FROM extracted WHERE profile_id=?",(profile_id,))
        with connect() as con:
            if file_ids:
                marks=','.join('?' for _ in file_ids)
                cur=con.execute(f"SELECT id,file_id,line_no,text FROM records WHERE file_id IN ({marks}) ORDER BY id",file_ids)
            else:
                cur=con.execute("SELECT r.id,r.file_id,r.line_no,r.text FROM records r JOIN files f ON f.id=r.file_id WHERE f.session_id=? ORDER BY r.id",(p["session_id"],))
            while True:
                rows=cur.fetchmany(BATCH_SIZE)
                if not rows: break
                for r in rows:
                    data=match_record(rx,r["text"])
                    if data is None: continue
                    fields.update(data.keys()); total+=1
                    batch.append((profile_id,r["id"],r["file_id"],r["line_no"],json.dumps(data,ensure_ascii=False),int("event" in data)))
                if len(batch)>=BATCH_SIZE:
                    con.executemany("INSERT INTO extracted(profile_id,record_id,file_id,line_no,data_json,event) VALUES(?,?,?,?,?,?)",batch); batch=[]
            if batch: con.executemany("INSERT INTO extracted(profile_id,record_id,file_id,line_no,data_json,event) VALUES(?,?,?,?,?,?)",batch)
        with connect() as con: con.execute("UPDATE profiles SET status='ready',match_count=?,fields_json=? WHERE id=?",(total,json.dumps(sorted(fields)),profile_id))
    except Exception as exc:
        with connect() as con: con.execute("UPDATE profiles SET status='error',error=? WHERE id=?",(str(exc),profile_id))
