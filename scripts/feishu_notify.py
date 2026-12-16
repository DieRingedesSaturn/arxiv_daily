"""飞书企业自建应用机器人推送脚本。

读取 ATel 任务写入的待推送 JSON，通过自建应用机器人发送交互卡片。
环境变量：
    FEISHU_APP_ID
    FEISHU_APP_SECRET
    FEISHU_CHAT_ID
    SITE_URL（可选）
    ATEL_NOTIFY_FILE（可选，默认 .cache/atel_notify.json）
"""
import argparse
import json
import os

import requests

DEFAULT_NOTIFY_FILE = ".cache/atel_notify.json"
DEFAULT_SITE_URL = "https://DieRingedesSaturn.github.io/arxiv_daily"
MAX_ITEMS_PER_CARD = 5


def get_tenant_access_token(app_id: str, app_secret: str) -> str:
    """获取飞书自建应用 tenant_access_token。"""
    resp = requests.post(
        "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
        json={"app_id": app_id, "app_secret": app_secret},
        timeout=20,
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("code", -1) != 0:
        raise RuntimeError(f"获取 tenant_access_token 失败: {data}")
    return data["tenant_access_token"]


def send_card(token: str, chat_id: str, card: dict) -> None:
    """以自建应用机器人身份向群聊发送交互卡片。"""
    resp = requests.post(
        "https://open.feishu.cn/open-apis/im/v1/messages",
        params={"receive_id_type": "chat_id"},
        headers={"Authorization": f"Bearer {token}"},
        json={
            "receive_id": chat_id,
            "msg_type": "interactive",
            "content": json.dumps(card, ensure_ascii=False),
        },
        timeout=20,
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("code", -1) != 0:
        raise RuntimeError(f"飞书发送失败: {data}")


def build_card(atels: list[dict], site_url: str = DEFAULT_SITE_URL) -> dict:
    """将 ATel 条目组装成飞书交互卡片。"""
    atels = sorted(atels, key=lambda x: x.get("score", 0), reverse=True)
    sections = []
    for item in atels:
        sections.append(
            f"**[{item.get('score', 0)}] ATel {item.get('id')}** · "
            f"`{item.get('object_name', 'Unknown')}`\n"
            f"[{item.get('title', '')}]({item.get('link', '')})\n\n"
            f"{item.get('summary_md', '')}"
        )

    site_url = site_url.rstrip("/")
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "blue",
            "title": {
                "tag": "plain_text",
                "content": f"ATel 每日更新 · {len(atels)} 条",
            },
        },
        "elements": [
            {"tag": "markdown", "content": "\n\n---\n\n".join(sections)},
            {"tag": "hr"},
            {
                "tag": "markdown",
                "content": f"[查看全部 ATel 汇总]({site_url}/atels/)",
            },
        ],
    }


def chunk_atels(atels: list[dict], size: int = MAX_ITEMS_PER_CARD) -> list[list[dict]]:
    """按固定条目数分组，避免单张卡片超过飞书消息大小限制。"""
    return [atels[i:i + size] for i in range(0, len(atels), size)]


def _load_atels(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError(f"待推送数据格式错误，应为列表: {path}")
    return data


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="推送 ATel 每日总结到飞书群")
    parser.add_argument(
        "--file",
        default=os.environ.get("ATEL_NOTIFY_FILE", DEFAULT_NOTIFY_FILE),
        help="ATel 待推送 JSON 文件路径",
    )
    args = parser.parse_args(argv)

    credentials = {
        "FEISHU_APP_ID": os.environ.get("FEISHU_APP_ID", "").strip(),
        "FEISHU_APP_SECRET": os.environ.get("FEISHU_APP_SECRET", "").strip(),
        "FEISHU_CHAT_ID": os.environ.get("FEISHU_CHAT_ID", "").strip(),
    }
    if not any(credentials.values()):
        print("飞书机器人未配置，跳过推送。")
        return 0

    missing = [name for name, value in credentials.items() if not value]
    if missing:
        raise RuntimeError("飞书机器人配置不完整，缺少: " + ", ".join(missing))

    atels = _load_atels(args.file)
    if not atels:
        print("没有新增 ATel，跳过推送。")
        return 0

    site_url = os.environ.get("SITE_URL", DEFAULT_SITE_URL)
    token = get_tenant_access_token(
        credentials["FEISHU_APP_ID"],
        credentials["FEISHU_APP_SECRET"],
    )
    batches = chunk_atels(sorted(atels, key=lambda x: x.get("score", 0), reverse=True))
    for batch in batches:
        send_card(token, credentials["FEISHU_CHAT_ID"], build_card(batch, site_url))

    print(f"已推送 {len(atels)} 条 ATel 到飞书群。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
