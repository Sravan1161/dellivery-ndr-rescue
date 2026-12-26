import json
import sqlite3
import threading
import time
import uuid

SCHEMA = """
create table if not exists conversations(id text primary key, tenant text, awb text, data text,
  created real, updated real, unique(tenant, awb));
create table if not exists messages(seq integer primary key autoincrement, conv text, who text, text text, at real);
create table if not exists events(seq integer primary key autoincrement, tenant text, awb text, kind text,
  detail text, at real);
create table if not exists optouts(tenant text, phone_hash text, primary key(tenant, phone_hash));
"""


class Store:
    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript(SCHEMA)
        self.lock = threading.RLock()

    def _run(self, sql, args=()):
        with self.lock:
            rows = self.db.execute(sql, args).fetchall()
            self.db.commit()
            return rows

    def create(self, tenant, awb, data):
        cid, now = uuid.uuid4().hex, time.time()
        self._run("insert into conversations values(?,?,?,?,?,?)", (cid, tenant, awb, json.dumps(data), now, now))
        return self.get(cid)

    def _row(self, r):
        return {"id": r[0], "tenant": r[1], "awb": r[2], **json.loads(r[3]), "created": r[4], "updated": r[5]}

    def get(self, cid):
        rows = self._run("select * from conversations where id=?", (cid,))
        return self._row(rows[0]) if rows else None

    def find(self, tenant, awb):
        rows = self._run("select * from conversations where tenant=? and awb=?", (tenant, awb))
        return self._row(rows[0]) if rows else None

    def all(self):
        return [self._row(r) for r in self._run("select * from conversations order by updated desc")]

    def save(self, conv):
        data = {k: v for k, v in conv.items() if k not in ("id", "tenant", "awb", "created", "updated")}
        conv["updated"] = time.time()
        self._run("update conversations set data=?, updated=? where id=?",
                  (json.dumps(data), conv["updated"], conv["id"]))

    def add_message(self, cid, who, text):
        self._run("insert into messages(conv,who,text,at) values(?,?,?,?)", (cid, who, text, time.time()))

    def messages(self, cid):
        return [{"who": w, "text": t, "at": a} for w, t, a in
                self._run("select who,text,at from messages where conv=? order by seq", (cid,))]

    def event(self, conv, kind, detail=""):
        self._run("insert into events(tenant,awb,kind,detail,at) values(?,?,?,?,?)",
                  (conv["tenant"], conv["awb"], kind, detail, time.time()))

    def timeline(self, tenant, awb):
        return [{"kind": k, "detail": d, "at": a} for k, d, a in
                self._run("select kind,detail,at from events where tenant=? and awb=? order by seq", (tenant, awb))]

    def opt_out(self, tenant, phone_hash):
        self._run("insert or ignore into optouts values(?,?)", (tenant, phone_hash))

    def is_opted_out(self, tenant, phone_hash):
        return bool(self._run("select 1 from optouts where tenant=? and phone_hash=?", (tenant, phone_hash)))
