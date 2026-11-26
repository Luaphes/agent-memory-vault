"""通知出口。默认打印到 stdout；配置 notify.kind=feishu 时推送飞书交互式卡片。

只有监控在异常时推送，全部正常时静默——推送统一从这一个出口走，避免多个 agent 刷屏。
"""
import json
import sys

from .config import settings


def send(title, template, markdown, note=None):
    kind = settings()["notify"].get("kind", "stdout")
    if kind == "feishu":
        return _send_feishu(title, template, markdown, note)
    print(f"[{template}] {title}\n{markdown}" + (f"\n({note})" if note else ""))
    return True


def _send_feishu(title, template, markdown, note):
    import requests
    cfg = settings()["notify"]["feishu"]
    s = settings()
    app_id, app_secret, chat_id = (s.secret(cfg["app_id_env"]), s.secret(cfg["app_secret_env"]),
                                   s.secret(cfg["chat_id_env"]))
    if not all([app_id, app_secret, chat_id]):
        print("❌ 缺少飞书凭证（见 notify.feishu.*_env）", file=sys.stderr)
        return False
    base = cfg.get("base_url", "https://open.feishu.cn").rstrip("/")
    auth = requests.post(f"{base}/open-apis/auth/v3/tenant_access_token/internal",
                         json={"app_id": app_id, "app_secret": app_secret}, timeout=15)
    token = auth.json()["tenant_access_token"]
    elements = [{"tag": "div", "text": {"tag": "lark_md", "content": markdown}}]
    if note:
        elements.append({"tag": "note", "elements": [{"tag": "plain_text", "content": note}]})
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": title}, "template": template},
            "elements": elements}
    resp = requests.post(
        f"{base}/open-apis/im/v1/messages?receive_id_type=chat_id",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"},
        json={"receive_id": chat_id, "msg_type": "interactive", "content": json.dumps(card, ensure_ascii=False)},
        timeout=15,
    )
    result = resp.json()
    if result.get("code") == 0:
        print("✅ 卡片已发送")
        return True
    print(f"❌ 发送失败: {result.get('msg', result)}", file=sys.stderr)
    return False
