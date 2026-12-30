"""The request selects fixed cases. No origin, path, argument or binary is supplied by CI."""
import json
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
TITLES = {"feishu": "飞书", "dingtalk": "钉钉"}
HOSTS = {
    "dingtalk": ("www.dingtalk.com", "dtapp-pub.dingtalk.com"),
    "feishu": ("www.feishu.cn", "lf26-ug-sign.feishucdn.com",
               "lf9-ug-sign.feishucdn.com", "lf3-ug-sign.feishucdn.com"),
}
STEPS = {
    "cancel": ("session", "card", "cancelled", "done"),
    "new": ("session", "search", "card", "review", "authorization", "claimed",
            "downloaded", "transaction", "done"),
    "first": ("session", "open", "launched", "done"),
    "reopen": ("session", "open", "launched", "done"),
    "remove": ("session", "review", "authorization", "transaction", "done"),
}
OPEN = ("first", "reopen")
PRODUCT = "MingLarkQA"
TOKEN = b"Ming 27 - no vendor DEB on this medium\n"


def require(value, reason="identity"):
    if not value:
        raise RuntimeError(reason)


def unique(pairs):
    require(len(dict(pairs)) == len(pairs))
    return dict(pairs)


def request(path=HERE / "request.json"):
    require(path.is_file() and path.resolve() == path and 0 < path.stat().st_size <= 512)
    obj = json.loads(path.read_bytes(), object_pairs_hook=unique)
    require(type(obj) is dict and set(obj) == {"apps", "image", "attempt"})
    apps, image = obj["apps"], obj["image"]
    require(type(apps) is list and 1 <= len(apps) <= len(TITLES)
            and all(type(a) is str and a in TITLES for a in apps) and len(set(apps)) == len(apps)
            and type(obj["attempt"]) is int and 1 <= obj["attempt"] <= 99 and type(image) is str
            and re.fullmatch(r"[1-9][0-9]{5,15} [a-f0-9]{40} [a-f0-9]{64} [1-9][0-9]{8,9}", image)
            and int(image.split()[0]) > 52569625288)
    return obj


def notice(heading, body, plan, default, close):
    lines = body.splitlines()
    return (heading == "从厂商下载并安装%s？" % TITLES[plan["app"]]
            and default == close == "cancel" and len(lines) >= 3
            and lines[1] == HOSTS[plan["app"]][1]
            and lines[0].startswith(plan["new"]["version"] + " · amd64 · ")
            and "SHA256" in body and "HTTPS" in body and "未验证厂商签名" in body)


def transfers(app, counts):
    allowed = HOSTS[app]
    # Exactly one selector and one CDN connection across all eligible nodes.
    if set(counts) != set(allowed):
        return False
    urls = [counts[h] for h in allowed if counts[h]]
    return (len(urls) == 2 and bool(counts[allowed[0]]) and all(
        all(row.get(k) == 1 for k in ("started", "hello", "origin", "connected", "sent", "received"))
        and not any(k in row for k in ("failed", "timeout")) for row in urls)
        and not urls[0].get("mib") and urls[1].get("bulk") == 1)


if __name__ == "__main__":
    selected = request()
    print("apps=" + json.dumps(selected["apps"], separators=(",", ":")))
    print("image=" + selected["image"])
