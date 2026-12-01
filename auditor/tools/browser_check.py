"""Offline Firefox clicks against the actual recorded-mode product."""
import argparse
import base64
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from PIL import Image, ImageChops


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        return sock.getsockname()[1]


def wait(check):
    end=time.monotonic()+20
    while time.monotonic()<end:
        try:
            if value:=check():
                return value
        except OSError:
            pass
        time.sleep(.08)
    raise TimeoutError("Browser or local product did not complete")


def connect(p):
    return socket.create_connection(("127.0.0.1",p),.5)


def stop(proc):
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


class Driver:
    def __init__(self,socket):
        self.conn=socket
        self.conn.settimeout(25)
        self.reader=socket.makefile("rb")
        self.sequence=0
        self.receive()

    def receive(self):
        prefix=bytearray()
        while (byte:=self.reader.read(1))!=b":":
            if not byte:
                raise EOFError("Firefox automation connection closed")
            prefix.extend(byte)
        return json.loads(self.reader.read(int(prefix)))

    def command(self,name,params):
        self.sequence+=1
        wire=json.dumps([0,self.sequence,name,params]).encode()
        self.conn.sendall(str(len(wire)).encode()+b":"+wire)
        _,seq,error,answer=self.receive()
        assert seq==self.sequence
        if error:
            raise RuntimeError(error["message"])
        return answer

    def js(self,script,*args):
        return self.command("WebDriver:ExecuteScript",dict(script=script,args=list(args),newSandbox=False))["value"]

    def click(self,value,using="css selector"):
        result=self.command("WebDriver:FindElement",dict(using=using,value=value))
        values=result.get("value",result)
        self.command("WebDriver:ElementClick",{"id":next(iter(values.values()))})

    def screenshot(self):
        answer=self.command("WebDriver:TakeScreenshot",{"full":False})
        return base64.b64decode(answer.get("value") if isinstance(answer,dict) else answer)


def indexed(path):
    return {r["audit_unit_id"]:r for l in path.read_text().splitlines() if (r:=json.loads(l))}


def verify(driver,base,run,inputs,selected,out,append_name):
    driver.command("WebDriver:Navigate",{"url":base})
    wait(lambda:driver.js("return document.querySelector('#rule-filter').options.length > 0"))
    tasks=indexed(inputs)
    predictions=indexed(run/"predictions.jsonl")
    clicks=[]
    for uid,needles in selected.items():
        task,pred=tasks[uid],predictions[uid]
        rule=task["rule_id"]+"@"+task["rule_version"]
        driver.js("""
            for(const [id,v] of [['rule-filter',arguments[0]],['task-select',arguments[1]]]) {
                const el=document.getElementById(id); el.value=v;
                if (el.value!==v) throw Error('missing task option');
                el.dispatchEvent(new Event('change'));
            }
        """,rule,uid)
        driver.click(".detail-card summary")
        rule_text=driver.js("return document.querySelector('details').open && document.querySelector('#rule-text').textContent")
        assert rule_text
        driver.click("#run")
        wait(lambda:driver.js("return document.querySelectorAll('.evidence-link').length>0"))
        for index,(needle,mid) in enumerate(needles,1):
            matches=[(j,e) for j,e in enumerate(pred["evidence"]) if needle in e["fact"] and e["material_id"]==mid]
            assert len(matches)==1,matches
            position,proof=matches[0]
            driver.click(f".evidence-link:nth-of-type({position+1})")
            state=wait(lambda:driver.js("""
                const img=document.getElementById('material-image'), crop=document.getElementById('evidence-crop');
                const qry=new URL(img.src).searchParams;
                const preview=document.getElementById('crop-preview');
                if(qry.get('material')!==arguments[0] || !img.complete || !img.naturalWidth ||
                   preview.hidden===arguments[1]) return false;
                const box=document.getElementById('evidence-box');
                return {material:qry.get('material'),page:Number(qry.get('page')),width:crop.width,height:crop.height,
                        coordinates:[box.style.left,box.style.top,box.style.width,box.style.height],
                        selected:document.querySelector('.evidence-link[aria-pressed="true"]')?.textContent,
                        crop:preview.hidden ? null : crop.toDataURL('image/png'),runtime:document.getElementById('runtime').textContent,
                        location:document.getElementById('location').textContent,
                        rule:document.getElementById('rule-version').textContent,
                        label:document.getElementById('verdict').dataset.state};
            """,mid,"bbox" in proof))
            assert state["page"]==proof["page_index"] and needle in state["selected"]
            assert state["label"]==pred["label"] and pred["artifact_version"] in state["runtime"]
            assert "视觉请求 0 次" in state["runtime"]
            crop=out/f"{append_name}-{uid[:9]}-{index}-crop.png"
            raw_crop=state.pop("crop")
            material,=[m for m in task["materials"] if m["material_id"]==mid and m["page_index"]==state["page"]]
            with Image.open(inputs.parent/material["relative_path"]) as img:
                if "bbox" in proof:
                    crop.write_bytes(base64.b64decode(raw_crop.split(",",1)[1]))
                    from math import floor,ceil
                    x1,y1,x2,y2=proof["bbox"]
                    coords=(floor(x1*img.width),floor(y1*img.height),ceil(x2*img.width),ceil(y2*img.height))
                    with Image.open(crop) as browser_crop:
                        assert ImageChops.difference(img.convert("RGB").crop(coords),browser_crop.convert("RGB")).getbbox() is None
                    percentages=[float(v.removesuffix("%"))/100 for v in state["coordinates"]]
                    assert all(abs(a-b)<0.00001 for a,b in zip(percentages,(x1,y1,x2-x1,y2-y1),strict=True))
                else:
                    assert raw_crop is None and "仅可定位到源页" in state["location"]
                    coords=None
                    crop=out/f"{append_name}-{uid[:9]}-{index}-source.png"
                    img.save(crop)
            screenshot=out/f"{append_name}-{uid[:9]}-{index}.png"
            screenshot.write_bytes(driver.screenshot())
            clicks.append(state|dict(audit_unit_id=uid,exported_bbox=proof.get("bbox"),pixel_xyxy=coords,crop=crop.name,
                                      screenshot=screenshot.name,exact_source_pixels=True,rule_text=rule_text))
        if task["rule_id"] == "R041":
            text=driver.js("return document.getElementById('weight-calculation').textContent")
            assert "实际差值 7.5 g" in text and "750 g × 1% = 7.5 g" in text and "恰好等于上限" in text
        if task["rule_id"] == "R005":
            text=driver.js("return document.getElementById('number-views').textContent")
            assert text.count("QLAB-753826")==2
        if task["rule_id"] == "R048":
            text=driver.js("return document.querySelector('[aria-label=日期来源]').textContent")
            assert "任务 · 撤回日 2029-07-12" in text and "有效截止日 2029-12-31" in text
        driver.click(".detail-card summary")
    return clicks


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out",type=Path,required=True)
    cli.add_argument("--artifacts",type=Path)
    cli.add_argument("--run",type=Path)
    args=cli.parse_args()
    root=Path(__file__).resolve().parents[1]
    args.source=root/"src"
    args.artifacts=args.artifacts or root/"build"
    args.out.mkdir(parents=True)
    env={k:v for k,v in os.environ.items() if k.lower() not in
         ("openai_api_key","openai_base_url","http_proxy","https_proxy","all_proxy","no_proxy")}
    inputs=root/"demo/inputs/tasks.jsonl"
    run=args.run or root/"demo/result"
    focus_tasks=indexed(inputs)
    selections={}
    for uid,task in focus_tasks.items():
        rid=task["rule_id"]
        if rid in {"R005","R035","R060"}:
            needle={"R005":"QLAB-753826","R060":"EDU-753","R035":"保持干燥"}[rid]
            selections[uid]=[(needle,m["material_id"]) for m in task["materials"]]
        elif rid=="R041":
            selections[uid]=[("重量",m["material_id"]) for m in task["materials"]]
        elif rid in {"R043","R048"}:
            prediction=indexed(run/"predictions.jsonl")[uid]
            selections[uid]=[(proof["fact"],proof["material_id"]) for proof in prediction["evidence"]]
    demos=[("evidence",run,inputs,selections)]
    checks=[]
    with TemporaryDirectory(prefix="audit-004-firefox-") as profile:
        managed=port()
        (Path(profile)/"user.js").write_text(f'user_pref("marionette.port",{managed});\n'
            'user_pref("network.proxy.type",0);\nuser_pref("app.update.enabled",false);\n'
            'user_pref("network.dns.disablePrefetch",true);\nuser_pref("network.prefetch-next",false);\n'
            'user_pref("datareporting.healthreport.uploadEnabled",false);\n')
        firefox=subprocess.Popen(["firefox","--headless","--no-remote","--profile",profile,"--marionette","about:blank"],
                                 env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            with wait(lambda:connect(managed)) as resources:
                browser=Driver(resources)
                browser.command("WebDriver:NewSession",{"capabilities":{}})
                for name,run,inputs,selected in demos:
                    p=port()
                    with (args.out/f"{name}-server.log").open("wb") as log:
                        command=[sys.executable,"-B",str(args.source/"app.py"),"serve","--recorded","--run",str(run),
                            "--artifacts",str(args.artifacts),"--input",str(inputs),"--port",str(p)]
                        proc=subprocess.Popen(command,env=env,stdout=log,stderr=subprocess.STDOUT)
                        try:
                            with wait(lambda:connect(p)):
                                pass
                            checks.extend(verify(browser,f"http://127.0.0.1:{p}/",run,inputs,selected,args.out,name))
                        finally:
                            stop(proc)
        finally:
            stop(firefox)
    (args.out/"checks.json").write_text(json.dumps(checks,ensure_ascii=False,indent=2)+"\n")
    print(len(checks),"Firefox clicks matched the actual exported evidence pixels")


if __name__=="__main__":
    main()
