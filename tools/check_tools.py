#!/usr/bin/env python3
"""기본 조작 도구 점검: 설치 여부와 버전을 값으로 보고한다.
없는 도구는 missing으로 표시하고 설치 경로를 안내한다. 비밀은 출력하지 않는다."""
import json, os, shutil, subprocess, sys
from pathlib import Path
TOOLS = [
 ("adb", [str(Path.home()/"workspace/tools/platform-tools/adb"), "adb"], ["version"]),
 ("tailscale", ["tailscale"], ["--version"]),
 ("java", [str(Path.home()/"android-tools/jdk/bin/java"), "java"], ["-version"]),
 ("python3", ["python3"], ["--version"]),
 ("openssl", ["openssl"], ["version"]),
 ("curl", ["curl"], ["--version"]),
 ("git", ["git"], ["--version"]),
 ("gh", ["gh"], ["--version"]),
]
def check():
 out={}
 for name,cands,args in TOOLS:
  path=next((c for c in cands if os.path.exists(c) or shutil.which(c)),None)
  if not path: out[name]={"installed":False}; continue
  try:
   r=subprocess.run([path]+args,capture_output=True,text=True,timeout=10)
   ver=(r.stdout or r.stderr).strip().splitlines()[0] if (r.stdout or r.stderr).strip() else ""
   out[name]={"installed":True,"path":path,"version":ver[:120]}
  except Exception as e: out[name]={"installed":True,"path":path,"error":type(e).__name__}
 sdk=Path.home()/"android-tools/sdk"
 out["android_sdk"]={"installed":sdk.exists(),"path":str(sdk)}
 key=Path.home()/".config/nyangson/nyangson-release.keystore"
 out["signing_keystore"]={"present":key.exists(),"mode":oct(key.stat().st_mode)[-3:] if key.exists() else None,
  "external_backup":"unknown_report_required"}
 return out
if __name__=="__main__":
 print(json.dumps(check(),ensure_ascii=False,indent=2))
