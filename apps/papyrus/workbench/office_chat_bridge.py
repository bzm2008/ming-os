"""Private desktop sidecar: scoped prompt in, typed suggestion out, no document access."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
from urllib.parse import urlsplit
from urllib.request import build_opener, ProxyHandler, HTTPRedirectHandler, Request
from .native_sca import plan_edit

ACTIONS = {"word":"wordRewrite", "slide":"slideBox", "pdf":"pdfNote"}
REPLY_RULES = {
    "word":"按用户指令重写选中文字。要求标题时只写标题（6到12字），不能复制输入句子。",
    "slide":"拟写一行能放进幻灯片的中文文案，8到20字，不加项目符号。",
    "pdf":"拟写一句短的校对提醒，用祈使句提醒补充缺项。不要补写任何日期、时间、地点或报名信息，也不要编造事实。",
}

class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def local_plan(port, kind, prompt, selection):
    req = {
        "model":"local-qwen", "stream":False, "temperature":0.22, "seed":42,
        "max_tokens":68,
        "messages":[
          {"role":"system", "content":(
            "你是办公编辑助手。只用中文。"+REPLY_RULES[kind]+
            "直接输出一行正文，不加解释，不加引号，不加标题，不使用 Markdown。")},
          {"role":"user", "content":"需求："+prompt+("\n选中文字："+selection if selection else "")}
        ],
    }
    address=f"http://127.0.0.1:{port}/v1/chat/completions"
    with build_opener(ProxyHandler({}),_NoRedirect()).open(Request(address,
            json.dumps(req,ensure_ascii=False).encode(),
            {"Content-Type":"application/json","Authorization":"Bearer "+os.environ.get("PAPYRUS_MODEL_TOKEN","")},method="POST"),timeout=60) as response:
        data=response.read(180001)
    if len(data)>180000:raise ValueError("模型响应过大。")
    try:
        message=json.loads(data)["choices"][0]["message"]["content"].strip()
    except (KeyError,IndexError,AttributeError,TypeError,ValueError) as exc:
        raise ValueError("本地模型未返回可写入的文字。") from exc
    def line(s):
        return re.sub(r"^(?:宣传语|批注|改写(?:结果)?|便签)(?:[：:])\s*","",s).strip(' \t\r\n`“”"')
    parts=[line(s) for s in message.splitlines() if line(s) and not line(s).startswith("<")]
    text=parts[0] if parts else ""
    if len(re.findall(r"[一-龥]",text)) < 4 or len(text)>120 or any(ord(c)<32 for c in text) or (selection and text.strip()==selection.strip()):
        raise ValueError("本地模型没有生成合适的一行中文，文档未修改。")
    if kind=="pdf" and not re.search(r"[0-9０-９]",prompt) and re.search(r"[0-9０-９]|(?:星期|周)[一二三四五六日天]|上午|下午",text):
        raise ValueError("模型擅自补了具体日期或时间，请重试；未修改 PDF。")
    return {"action":ACTIONS[kind],"value":text,"reply":"本地模型生成的建议，尚未写入。"}

def _parse(body):
    if not isinstance(body,dict) or set(body)-{"kind","prompt","selection"}:raise ValueError("无法识别编辑请求。")
    kind=body.get("kind")
    prompt=body.get("prompt")
    selection=body.get("selection","")
    if kind not in ACTIONS or not isinstance(prompt,str) or not 0<len(prompt.strip())<=1000:
        raise ValueError("请输入支持的文字、演示或 PDF 编辑请求。")
    if not isinstance(selection,str) or len(selection)>320 or kind!="word" and selection:
        raise ValueError("发送的选区无效。")
    if kind=="word" and not selection.strip():raise ValueError("请先选中文字并确认发送选区。")
    return kind,prompt.strip(),selection

def run_bridge(port, local_port, config_file):
    token=secrets.token_urlsafe(32)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def valid_host(self):
            return self.headers.get("Host")==f"127.0.0.1:{self.server.server_port}"
        def origin(self):
            raw=self.headers.get("Origin","")
            if raw=="null":return raw
            u=urlsplit(raw)
            return raw if u.scheme in {"ascdesktop","asc","file"} and not u.username else ""
        def reply(self,status,body=None):
            data=json.dumps(body,ensure_ascii=False).encode() if body is not None else b""
            self.send_response(status)
            origin=self.origin()
            if origin:
                self.send_header("Access-Control-Allow-Origin",origin)
                self.send_header("Access-Control-Allow-Methods","POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers","Authorization, Content-Type")
                self.send_header("Access-Control-Allow-Private-Network","true")
            self.send_header("Content-Type","application/json; charset=utf-8")
            self.send_header("Content-Length",str(len(data)))
            self.send_header("Cache-Control","no-store")
            self.send_header("X-Content-Type-Options","nosniff")
            self.end_headers();self.wfile.write(data)
        def do_OPTIONS(self):
            if self.path!="/plan" or not self.valid_host() or not self.origin():
                self.reply(403);return
            self.reply(204)
        def do_POST(self):
            if (not self.valid_host() or self.path!="/plan" or not self.origin()
                or not secrets.compare_digest(self.headers.get("Authorization",""),"Bearer "+token)):
                self.reply(403,{"error":"不是当前桌面模型会话。"});return
            try:
                size=int(self.headers.get("Content-Length","0"))
                if self.headers.get_content_type()!="application/json" or not 0<size<=16384:
                    raise ValueError("请求格式或长度无效。")
                kind,prompt,selection=_parse(json.loads(self.rfile.read(size)))
                if local_port:
                    plan=local_plan(local_port,kind,prompt,selection)
                else:
                    plan=plan_edit(kind,prompt,selection,share_selection=bool(selection))
                self.reply(200,plan)
            except (OSError,ValueError,KeyError,TypeError) as exc:
                info=str(exc)[:200] if isinstance(exc,ValueError) else "模型没有响应，未修改文件。"
                self.reply(400,{"error":info})
    server=ThreadingHTTPServer(("127.0.0.1",port),Handler)
    config={"url":f"http://127.0.0.1:{server.server_port}/plan","token":token,"mode":"local" if local_port else "scallion"}
    with open(os.open(config_file,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w",encoding="utf-8") as f:
        json.dump(config,f)
    try:server.serve_forever()
    finally:
        server.server_close()
        Path(config_file).unlink(missing_ok=True)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--port",type=int,default=0)
    p.add_argument("--local-model-port",type=int,default=0)
    p.add_argument("--config",required=True)
    a=p.parse_args()
    run_bridge(a.port,a.local_model_port,a.config)
