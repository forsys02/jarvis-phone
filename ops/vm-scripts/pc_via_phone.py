#!/usr/bin/env python3
import json,sys,time,urllib.request,pathlib
cfg=json.loads(pathlib.Path.home().joinpath(".config/nyangson/pc-token.json").read_text())
pair=json.loads(pathlib.Path.home().joinpath("jarvis-phone-relay/pair.json").read_text())
def call(tool,args):
 body=json.dumps({"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":tool,"arguments":{**args,"ack_manual_version":"2026-12-29.1"}}})
 step={"action":"http_post","url":f"http://{cfg['pc_host']}:{cfg['pc_port']}/","body":body,
  "headers":{"Content-Type":"application/json","Authorization":"Bearer "+cfg["token"]},"timeout_ms":20000}
 import uuid
 payload_step={"action":"http_post","payload":{k:v for k,v in step.items() if k!="action"}}
 req=urllib.request.Request("http://127.0.0.1:8787/tasks",data=json.dumps({"action":"batch","target_package":"com.binu.nyangson","payload":{"steps":[payload_step],"observe":"none"},"idempotency_key":uuid.uuid4().hex,"ttl_seconds":120}).encode(),
  headers={"Content-Type":"application/json","Authorization":"Bearer "+pair["muse_token"]})
 t0=time.time()
 with urllib.request.urlopen(req,timeout=30) as r: task=json.loads(r.read())
 tid=task.get("task_id") or task.get("id")
 for _ in range(60):
  req=urllib.request.Request(f"http://127.0.0.1:8787/tasks/{tid}?timeout=10",headers={"Authorization":"Bearer "+pair["muse_token"]})
  with urllib.request.urlopen(req,timeout=30) as r: st=json.loads(r.read())
  if st.get("status") in ("done","failed","expired"):
   print(json.dumps({"elapsed_s":round(time.time()-t0,2),"task":st},ensure_ascii=False)); return
  time.sleep(0.5)
 print(json.dumps({"error":"timeout","task_id":tid}))
if __name__=="__main__":
 call(sys.argv[1] if len(sys.argv)>1 else "get_status", json.loads(sys.argv[2]) if len(sys.argv)>2 else {})
