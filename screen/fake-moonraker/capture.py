#!/usr/bin/env python3
"""Capture a read-only snapshot of the K1's Moonraker state (HTTP GET only).

Never POSTs, never opens a websocket. Output: snapshot/*.json + thumbnails.
"""
import json, os, sys, urllib.parse, urllib.request

if len(sys.argv) != 2:
    sys.exit("usage: capture.py http://<printer>:7125")
HOST = sys.argv[1].rstrip("/")
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "snapshot")
os.makedirs(OUT, exist_ok=True)

def get(path):
    with urllib.request.urlopen(HOST + path, timeout=20) as r:
        return r.read()

def getj(path):
    return json.loads(get(path))

def save(name, obj):
    with open(os.path.join(OUT, name), "w") as f:
        json.dump(obj, f, indent=1, sort_keys=True)

objs = getj("/printer/objects/list")["result"]["objects"]
save("objects_list.json", objs)
plain = [o for o in objs if not o.startswith("gcode_macro ")]
macros = [o for o in objs if o.startswith("gcode_macro ")]
q = "&".join(urllib.parse.quote(o) for o in plain)
save("objects_query.json", getj("/printer/objects/query?" + q))
# macro variables (small) for state the UI may show (e.g. switches' defaults)
q = "&".join(urllib.parse.quote(o) for o in macros)
save("macros_query.json", getj("/printer/objects/query?" + q))
for p in ["/printer/info", "/server/info", "/server/files/roots",
          "/server/config", "/machine/system_info", "/server/history/list?limit=10",
          "/server/files/list?root=gcodes"]:
    try:
        save(p.strip("/").replace("/", "_").split("?")[0] + ".json", getj(p))
    except Exception as e:
        print("skip", p, e)
# config file (settings, for macro params / descriptions)
cfg = getj("/printer/objects/query?configfile=settings")
save("configfile_settings.json", cfg)
files = getj("/server/files/list?root=gcodes")["result"]
files.sort(key=lambda f: -f.get("modified", 0))
os.makedirs(os.path.join(OUT, "thumbs"), exist_ok=True)
meta = {}
for f in files[:12]:
    p = f["path"]
    try:
        m = getj("/server/files/metadata?filename=" + urllib.parse.quote(p))["result"]
    except Exception as e:
        print("meta skip", p, e); continue
    meta[p] = m
    for t in m.get("thumbnails", []) or []:
        rel = os.path.join(os.path.dirname(p), t["relative_path"])
        dst = os.path.join(OUT, "thumbs", rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        try:
            with open(dst, "wb") as fh:
                fh.write(get("/server/files/gcodes/" + urllib.parse.quote(rel)))
        except Exception as e:
            print("thumb skip", rel, e)
save("files_metadata.json", meta)
print("objects", len(objs), "files", len(files), "meta", len(meta))
