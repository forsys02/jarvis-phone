#!/usr/bin/env python3
import urllib.request,json,pathlib,sys,time,uuid
tok=(pathlib.Path.home()/".config/nyangson/admin-token").read_text().strip()
def call(method,path,body=None):
    req=urllib.request.Request("http://127.0.0.1:8787"+path,data=json.dumps(body).encode() if body is not None else None,headers={"Authorization":"Bearer "+tok,"Content-Type":"application/json"},method=method)
    with urllib.request.urlopen(req,timeout=15) as r: return json.loads(r.read() or b"{}")
def run(action,payload=None):
    body={"action":action,"idempotency_key":uuid.uuid4().hex}
    if payload: body["payload"]=payload
    t=call("POST","/tasks",body); tid=t["id"]; start=time.time()
    while time.time()-start<60:
        t=call("GET",f"/tasks/{tid}?timeout=10")
        if t.get("status") in ("done","failed","expired","cancelled"):
            print(json.dumps({"action":action,"status":t.get("status"),"elapsed_sec":round(time.time()-start,2),"result":t.get("result"),"error":t.get("error")},ensure_ascii=False)[:6000]); return t
    print(json.dumps({"action":action,"status":"timeout","task":t},ensure_ascii=False)[:3000])
if __name__=="__main__":
    run(sys.argv[1], json.loads(sys.argv[2]) if len(sys.argv)>2 else None)
