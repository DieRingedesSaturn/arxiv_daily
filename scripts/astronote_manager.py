"""TNS AstroNotes 补充信源：抓取、解析与 AI 分析模块。

AstroNotes 页面无官方 API/RSS，采用低频网页抓取：
- 只读取公开列表页和新增条目的详情页；
- 遵守 TNS 速率限制，请求间隔默认 7 秒；
- 遇到 429 使用响应头中的重置时间退避。
"""
import datetime
import re
import time
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from config import (
    GEMINI_MODEL_LITE, PAID_MODEL, RESEARCH_INTEREST,
    TNS_ASTRONOTES_URL, TNS_BASE_URL, TNS_REQUEST_INTERVAL, TNS_USER_AGENT,
)
from schemas import AstroNoteAnalysis
from llm_api import generate_content_with_retry
from utils import logger

_SESSION = requests.Session()
_LAST_REQUEST_AT = 0.0


def astronote_id_key(note_id: str) -> tuple[int, int]:
    """将 YYYY-NNN 形式的 AstroNote ID 转为可排序的数值键。"""
    match = re.match(r"^\s*(\d{4})-(\d+)\s*$", str(note_id))
    if not match:
        return (0, 0)
    return (int(match.group(1)), int(match.group(2)))


def _throttle():
    global _LAST_REQUEST_AT
    remaining = TNS_REQUEST_INTERVAL - (time.monotonic() - _LAST_REQUEST_AT)
    if remaining > 0:
        time.sleep(remaining)
    _LAST_REQUEST_AT = time.monotonic()


def _request_get(url: str, max_retries: int = 3):
    """带限速和 429 退避的 GET 请求；失败时返回 None。"""
    headers = {"User-Agent": TNS_USER_AGENT}
    for attempt in range(max_retries):
        _throttle()
        try:
            resp = _SESSION.get(url, headers=headers, timeout=30)
        except requests.exceptions.RequestException as error:
            if attempt < max_retries - 1:
                logger.warning(f"TNS 请求失败，稍后重试: {error}")
                time.sleep(10)
                continue
            logger.error(f"TNS 请求失败: {url}: {error}")
            return None

        if resp.status_code == 429:
            retry_after = resp.headers.get("Retry-After")
            reset = resp.headers.get("x-rate-limit-reset")
            wait = 60
            try:
                if retry_after:
                    wait = int(retry_after)
                elif reset:
                    wait = int(reset)
            except ValueError:
                pass
            wait = max(wait, 1)
            logger.warning(f"TNS 触发限流，等待 {wait} 秒后重试 ({attempt + 1}/{max_retries})...")
            time.sleep(wait)
            continue

        if resp.status_code >= 400:
            logger.error(f"TNS 返回 HTTP {resp.status_code}: {url}")
            return None

        return resp

    logger.error(f"TNS 请求重试耗尽: {url}")
    return None


def parse_astronote_index(html: str) -> list[dict]:
    """解析 AstroNotes 列表页中的条目摘要。"""
    soup = BeautifulSoup(html, "html.parser")
    notes = []
    for div in soup.select("div.note[note-id]"):
        note_id = (div.get("note-id") or "").strip()
        if not note_id:
            continue
        link_tag = div.select_one("a.note-link")
        link = link_tag.get("href", "") if link_tag else ""
        if link:
            link = urljoin(TNS_BASE_URL, link)
        else:
            link = f"{TNS_BASE_URL}/astronotes/astronote/{note_id}"

        title_tag = div.select_one(".note-title")
        released_tag = div.select_one(".note-lastmodified")
        type_tag = div.select_one(".note-top-param.type a")
        group_tag = div.select_one(".link-groupid")
        coauthors_tag = div.select_one(".note-coauthors")

        related_objects = []
        for obj_link in div.select(".object-tooltip-link"):
            name = obj_link.get_text(strip=True)
            if name and name not in related_objects:
                related_objects.append(name)

        notes.append({
            "id": note_id,
            "title": title_tag.get_text(" ", strip=True) if title_tag else f"AstroNote {note_id}",
            "link": link,
            "note_type": type_tag.get_text(" ", strip=True) if type_tag else "",
            "released": released_tag.get_text(" ", strip=True) if released_tag else "",
            "source_group": group_tag.get_text(" ", strip=True) if group_tag else "",
            "coauthors": coauthors_tag.get_text(" ", strip=True) if coauthors_tag else "",
            "keywords": [
                node.get_text(strip=True)
                for node in div.select(".link-keyword")
                if node.get_text(strip=True)
            ],
            "related_objects": related_objects,
        })
    notes.sort(key=lambda item: astronote_id_key(item["id"]), reverse=True)
    return notes


def parse_astronote_detail(html: str, note_id: str) -> dict | None:
    """解析单个 AstroNote 详情页。"""
    soup = BeautifulSoup(html, "html.parser")
    title_tag = soup.select_one(".note-title")
    if not title_tag:
        return None

    def _text(selector: str, default: str = "") -> str:
        node = soup.select_one(selector)
        if not node:
            return default
        return node.get_text("\n", strip=True)

    date_raw = _text(".note-date")
    date_str = _format_released_date(date_raw)
    note_type = _text(".note-type")
    note_type = re.sub(r"^Type:\s*", "", note_type)
    authors = _text(".note-coauthors")
    authors = re.sub(r"^Authors:\s*", "", authors)
    source_group = _text(".note-groupid")
    source_group = re.sub(r"^Source Group:\s*", "", source_group)
    keywords = [
        node.get_text(strip=True)
        for node in soup.select(".note-keywords .link-keyword")
        if node.get_text(strip=True)
    ]

    abstract_node = soup.select_one(".note-abstract .abstract-wraapper") or soup.select_one(".note-abstract")
    abstract = abstract_node.get_text("\n", strip=True) if abstract_node else ""
    abstract = re.sub(r"^Abstract:\s*", "", abstract)
    body = _text(".note-body")

    related_objects = []
    for link in soup.select(".page-note-objects a, .objects-table-container a"):
        text = link.get_text(" ", strip=True)
        match = re.match(r"See object\s+(.+)", text)
        name = match.group(1).strip() if match else text.strip()
        if name and name not in related_objects:
            related_objects.append(name)

    link = f"{TNS_BASE_URL}/astronotes/astronote/{note_id}"
    return {
        "id": note_id,
        "title": title_tag.get_text(" ", strip=True),
        "date": date_str,
        "released": date_raw,
        "note_type": note_type,
        "authors": authors,
        "source_group": source_group,
        "keywords": keywords,
        "related_objects": related_objects,
        "abstract": abstract,
        "body": body,
        "content": "\n".join([
            f"Title: {title_tag.get_text(' ', strip=True)}",
            f"Type: {note_type}",
            f"Authors: {authors}",
            f"Source Group: {source_group}",
            f"Keywords: {', '.join(keywords)}",
            f"Related Objects: {', '.join(related_objects)}",
            f"Abstract: {abstract}",
            f"Body: {body}",
        ]),
        "link": link,
    }


def _format_released_date(raw: str) -> str:
    raw = (raw or "").strip()
    for fmt, has_time in (("%Y-%m-%d %H:%M:%S", True), ("%Y-%m-%d", False)):
        try:
            dt = datetime.datetime.strptime(raw, fmt)
            day = f"{dt.day:02d} {dt:%b %Y}"
            return f"{day} {dt:%H:%M} UTC" if has_time else f"{day} UTC"
        except ValueError:
            continue
    return raw


def get_astronotes_index(max_pages: int = 5, stop_at_id: str = "") -> list[dict]:
    """获取最新 AstroNotes 列表，按需向后翻页直到遇到 stop_at_id。"""
    notes = []
    seen = set()
    stop_key = astronote_id_key(stop_at_id) if stop_at_id else None

    for page in range(max_pages):
        url = TNS_ASTRONOTES_URL if page == 0 else f"{TNS_ASTRONOTES_URL}?page={page}"
        resp = _request_get(url)
        if resp is None:
            break
        page_notes = parse_astronote_index(resp.text)
        if not page_notes:
            break

        for note in page_notes:
            if note["id"] not in seen:
                seen.add(note["id"])
                notes.append(note)

        if stop_key is not None:
            if any(astronote_id_key(note["id"]) <= stop_key for note in page_notes):
                break
        if page == 0 and not stop_at_id:
            break

    notes.sort(key=lambda item: astronote_id_key(item["id"]), reverse=True)
    return notes


def fetch_astronote_detail(note_id: str) -> dict | None:
    """抓取并解析单个 AstroNote 详情页。"""
    url = f"{TNS_BASE_URL}/astronotes/astronote/{note_id}"
    resp = _request_get(url)
    if resp is None:
        return None
    try:
        return parse_astronote_detail(resp.text, note_id)
    except Exception as error:
        logger.error(f"解析 AstroNote {note_id} 失败: {error}")
        return None


def ai_summarize_astronote(note: dict) -> dict | None:
    """使用 LLM 分析 TNS AstroNote，提取核心信息并生成总结。"""
    prompt = f"""
    任务：分析 TNS AstroNote，提取核心信息并做极简总结。

    【研究兴趣与设备能力】
    {RESEARCH_INTEREST}

    【AstroNote 信息】
    {note['content']}
    """
    try:
        return generate_content_with_retry(
            model=GEMINI_MODEL_LITE, contents=prompt,
            schema=AstroNoteAnalysis, max_retries=3, base_delay=5, provider="google",
        )
    except Exception:
        logger.info("  [Fallback] AstroNote 免费 Lite 线路受限，尝试第三方付费 Lite 兜底...")
        try:
            return generate_content_with_retry(
                model=PAID_MODEL, contents=prompt,
                schema=AstroNoteAnalysis, max_retries=2, provider="openai",
            )
        except Exception:
            return None
