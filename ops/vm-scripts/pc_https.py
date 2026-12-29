#!/usr/bin/env python3
import subprocess,json,time,hmac,hashlib,pathlib,sys
home=pathlib.Path.home()/".config/nyangson"
secret=(home/"origin-secret.txt").read_text().strip()
tok=json.load(open(home/"pc-token.json")); token=list(tok.values())[0]
def call(tool,args=None,auth=True):
    body=json.dumps({"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":tool,"arguments":args or {}}})
    ts=str(int(time.time())); sig=hmac.new(secret.encode(),f"{ts}.{body}".encode(),hashlib.sha256).hexdigest()
    cmd=["curl","-sk","-m","30","-X","POST","https://mcp.byus.net:8989/mcp","-H",f"X-Nyangson-Origin: {ts}:{sig}","-H","Content-Type: application/json","-d",body]
    if auth: cmd[6:6]=["-H",f"Authorization: Bearer {token}"]
    return subprocess.check_output(cmd).decode()
if __name__=="__main__":
    print(call(sys.argv[1], json.loads(sys.argv[2]) if len(sys.argv)>2 else {}))
