"""飞书企业自建应用机器人推送脚本。

读取 ATel 任务写入的待推送 JSON，通过自建应用机器人发送交互卡片。
环境变量：
    FEISHU_APP_ID
    FEISHU_APP_SECRET
    FEISHU_CHAT_ID（可选；不填时按机器人所在群自动查找）
    FEISHU_CHAT_NAME（可选；机器人在多个群时用于匹配群名称）
    SITE_URL（可选）
    ATEL_NOTIFY_FILE（可选，默认 .cache/atel_notify.json）
"""
import argparse
import json
import os
import re
from pathlib import Path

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


def list_bot_chats(token: str) -> list[dict]:
    """获取机器人所在的群聊列表。"""
    chats = []
    page_token = None
    while True:
        params = {"page_size": 100}
        if page_token:
            params["page_token"] = page_token
        resp = requests.get(
            "https://open.feishu.cn/open-apis/im/v1/chats",
            params=params,
            headers={"Authorization": f"Bearer {token}"},
            timeout=20,
        )
        if resp.status_code >= 400:
            raise RuntimeError(
                f"获取群列表失败 HTTP {resp.status_code}: {resp.text}"
            )
        data = resp.json()
        if data.get("code", -1) != 0:
            raise RuntimeError(f"获取群列表失败: {data}")
        payload = data.get("data", {})
        chats.extend(payload.get("items", []))
        if not payload.get("has_more"):
            break
        page_token = payload.get("page_token")
        if not page_token:
            break
    return chats


def resolve_chat_id(token: str, chat_name: str = "") -> str:
    """未显式配置 chat_id 时，从机器人所在群中解析目标群。"""
    chats = list_bot_chats(token)
    if not chats:
        raise RuntimeError("机器人尚未加入任何群，请先将应用机器人拉入目标群。")

    if chat_name:
        matched = [chat for chat in chats if chat.get("name") == chat_name]
        if not matched:
            names = ", ".join(str(chat.get("name", "")) for chat in chats)
            raise RuntimeError(f"未找到名称为 '{chat_name}' 的群，当前群列表: {names}")
        if len(matched) > 1:
            raise RuntimeError(f"存在多个名称为 '{chat_name}' 的群，请改用 FEISHU_CHAT_ID。")
        return matched[0]["chat_id"]

    if len(chats) == 1:
        return chats[0]["chat_id"]

    names = ", ".join(str(chat.get("name", "")) for chat in chats)
    raise RuntimeError(
        f"机器人加入了多个群，请配置 FEISHU_CHAT_NAME 或 FEISHU_CHAT_ID。当前群列表: {names}"
    )


def build_card(atels: list[dict], site_url: str = DEFAULT_SITE_URL) -> dict:
    """将 ATel 条目组装成飞书交互卡片。"""
    atels = sorted(atels, key=lambda x: x.get("score", 0), reverse=True)
    sections = []
    for item in atels:
        source = item.get("source", "ATel")
        sections.append(
            f"**[{item.get('score', 0)}] {source} {item.get('id')}** · "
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


def _test_atels() -> list[dict]:
    return [
        {
            "id": "TEST",
            "title": "飞书机器人推送测试",
            "link": "https://www.astronomerstelegram.org/",
            "date": "",
            "score": 10,
            "object_name": "TEST",
            "classification": "Other",
            "summary_md": (
                "**爆发速递**: 这是一条来自 GitHub Actions 的测试消息。\n\n"
                "**观测短评**: 收到此消息说明飞书机器人推送链路正常。"
            ),
        }
    ]


def _latest_processed_atel(atels_dir: str = "./docs/atels") -> list[dict]:
    """从已生成的周报中取最近一条已处理 ATel。"""
    weekly_files = sorted(Path(atels_dir).glob("*-W*.md"), reverse=True)
    pattern = re.compile(
        r"### \[(\d+)\] \| ATel (\d+): \[(.*?)\]\((.*?)\)\s*\n"
        r"- \*\*日期\*\*: (.*?) \| \*\*源\*\*: `([^`]*)`\s*\n\n"
        r"(.*?)\n\n---",
        re.S,
    )
    for path in weekly_files:
        text = path.read_text(encoding="utf-8")
        match = pattern.search(text)
        if match:
            score, atel_id, title, link, date, source, summary = match.groups()
            return [
                {
                    "id": int(atel_id),
                    "title": title.strip(),
                    "link": link.strip(),
                    "date": date.strip(),
                    "score": int(score),
                    "object_name": source.strip(),
                    "classification": "Other",
                    "summary_md": summary.strip(),
                }
            ]
    raise RuntimeError(f"在 {atels_dir} 中没有找到已处理的 ATel。")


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
    parser.add_argument(
        "--test",
        action="store_true",
        help="发送测试卡片，不读取 ATel 数据",
    )
    parser.add_argument(
        "--latest",
        action="store_true",
        help="发送已处理的最新一条 ATel",
    )
    args = parser.parse_args(argv)

    app_id = os.environ.get("FEISHU_APP_ID", "").strip()
    app_secret = os.environ.get("FEISHU_APP_SECRET", "").strip()
    chat_id = os.environ.get("FEISHU_CHAT_ID", "").strip()
    chat_name = os.environ.get("FEISHU_CHAT_NAME", "").strip()

    if not app_id and not app_secret and not chat_id and not chat_name:
        print("飞书机器人未配置，跳过推送。")
        return 0

    credentials = {
        "FEISHU_APP_ID": app_id,
        "FEISHU_APP_SECRET": app_secret,
    }
    missing = [name for name, value in credentials.items() if not value]
    if missing:
        raise RuntimeError("飞书机器人配置不完整，缺少: " + ", ".join(missing))

    if args.test:
        atels = _test_atels()
    elif args.latest:
        atels = _latest_processed_atel()
    else:
        atels = _load_atels(args.file)
    if not atels:
        print("没有新增 ATel，跳过推送。")
        return 0

    site_url = os.environ.get("SITE_URL", DEFAULT_SITE_URL)
    token = get_tenant_access_token(app_id, app_secret)
    target_chat_id = chat_id or resolve_chat_id(token, chat_name)
    batches = chunk_atels(sorted(atels, key=lambda x: x.get("score", 0), reverse=True))
    for batch in batches:
        send_card(token, target_chat_id, build_card(batch, site_url))

    print(f"已推送 {len(atels)} 条 ATel 到飞书群。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
