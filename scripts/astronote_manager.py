"""TNS AstroNotes 补充信源：抓取、解析与 AI 分析模块。

AstroNotes 页面无官方 API/RSS，支持两种抓取方式：
- 配置 TINYFISH_API_KEY 时，通过 TinyFish REST API 抓取（避免 GitHub Actions 被 TNS 403 拦截）；
- 未配置时直连 TNS 网页，低频访问并遵守约 10 次/分钟限制；
- 遇到 429 使用响应头中的重置时间退避。
"""
import datetime
import hashlib
import re
import time
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from config import (
    GEMINI_MODEL_LITE, PAID_MODEL, RESEARCH_INTEREST,
    TINYFISH_API_KEY, TINYFISH_API_URL,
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


def _tinyfish_enabled() -> bool:
    return bool(TINYFISH_API_KEY.strip())


def _fetch_tinyfish(url: str, max_retries: int = 2):
    """通过 TinyFish REST API 抓取单个页面，返回包含 text/links 的条目。"""
    headers = {
        "X-API-Key": TINYFISH_API_KEY,
        "Content-Type": "application/json",
    }
    payload = {
        "urls": [url],
        "format": "markdown",
        "links": True,
        "ttl": 0,
    }
    last_error = ""
    for attempt in range(max_retries):
        try:
            resp = requests.post(
                TINYFISH_API_URL,
                headers=headers,
                json=payload,
                timeout=90,
            )
        except requests.exceptions.RequestException as error:
            last_error = str(error)
            if attempt < max_retries - 1:
                logger.warning(f"TinyFish 请求异常，稍后重试: {error}")
                time.sleep(5)
                continue
            break

        if resp.status_code >= 400:
            last_error = f"HTTP {resp.status_code}: {resp.text[:300]}"
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_retries - 1:
                logger.warning(f"TinyFish 返回 {resp.status_code}，稍后重试...")
                time.sleep(5)
                continue
            logger.error(f"TinyFish 请求失败: {url}: {last_error}")
            return None

        try:
            data = resp.json()
        except ValueError as error:
            logger.error(f"TinyFish 返回非 JSON: {url}: {error}")
            return None

        results = data.get("results") if isinstance(data, dict) else None
        if results is None and isinstance(data, dict) and isinstance(data.get("data"), dict):
            results = data["data"].get("results")
        if not isinstance(results, list) or not results:
            logger.error(f"TinyFish 返回格式异常: {url}: {str(data)[:300]}")
            return None
        item = results[0]
        if not isinstance(item, dict):
            logger.error(f"TinyFish 返回条目格式异常: {url}")
            return None
        text = item.get("text") or item.get("markdown") or item.get("content") or ""
        if not isinstance(text, str) or not text.strip():
            logger.error(f"TinyFish 未返回有效内容: {url}")
            return None
        item = dict(item)
        item["text"] = text
        return item

    logger.error(f"TinyFish 请求重试耗尽: {url}: {last_error}")
    return None


def _fingerprint(*parts) -> str:
    raw = "||".join(str(part or "") for part in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def parse_astronote_index_text(
    text: str,
    links=None,
    unresolved_out=None,
) -> list[dict]:
    """解析 TinyFish 返回的 AstroNotes 列表 Markdown/文本。"""
    text = (text or "").replace("\r\n", "\n")
    heading_re = re.compile(r"(?m)^[ \t#*]*AstroNote\b[^\n]*$")
    headings = list(heading_re.finditer(text))
    notes = []
    seen = set()

    for idx, match in enumerate(headings):
        raw_heading = re.sub(r"^[ \t#*]+", "", match.group(0)).strip().rstrip("*# ").strip()
        id_match = re.match(r"^AstroNote\s+(\d{4}-\d+)\s*$", raw_heading)
        block_end = headings[idx + 1].start() if idx + 1 < len(headings) else len(text)
        block = text[match.end():block_end]

        if not id_match:
            if unresolved_out is not None:
                unresolved_out.append({
                    "fingerprint": _fingerprint("heading", raw_heading),
                    "title": raw_heading[:200],
                    "released": "",
                    "raw_url": "",
                    "reason": "no_astronote_id",
                })
            continue

        note_id = id_match.group(1)
        if note_id in seen:
            continue
        seen.add(note_id)

        type_m = re.search(r"(?m)^\s*Type:\s*(.+?)\s*$", block)
        released_m = re.search(r"(?m)^\s*Released:\s*(.+?)\s*$", block)
        group_m = re.search(r"(?m)^\s*Source Group:\s*(.+?)\s*$", block)
        keywords_m = re.search(r"(?m)^\s*Keywords:\s*(.+?)\s*$", block)

        title = ""
        if released_m:
            for line in block[released_m.end():].splitlines():
                line = line.strip()
                if not line:
                    continue
                if line.startswith(("Source Group:", "Keywords:", "Related Objects:", "Abstract:")):
                    break
                title = line
                break
        if not title:
            for line in block.splitlines():
                line = line.strip()
                if not line or line.startswith((
                    "Type:", "Released:", "Source Group:", "Keywords:",
                    "Related Objects:", "Abstract:", "See object ",
                )):
                    continue
                title = line
                break

        related_objects = []
        for obj_m in re.finditer(r"(?m)^\s*See object\s+(.+?)\s*$", block):
            name = obj_m.group(1).strip().rstrip(",")
            if name and name not in related_objects:
                related_objects.append(name)

        keywords_line = keywords_m.group(1).strip() if keywords_m else ""
        keywords = [] if keywords_line.lower() in ("", "none") else [
            item.strip() for item in keywords_line.split(",") if item.strip()
        ]
        notes.append({
            "id": note_id,
            "title": (title or f"AstroNote {note_id}")[:300],
            "link": f"{TNS_BASE_URL}/astronotes/astronote/{note_id}",
            "note_type": type_m.group(1).strip() if type_m else "",
            "released": released_m.group(1).strip() if released_m else "",
            "source_group": group_m.group(1).strip() if group_m else "",
            "coauthors": "",
            "keywords": keywords,
            "related_objects": related_objects,
        })

    if not notes and links:
        link_ids = []
        for link in links:
            id_match = re.search(r"/astronotes/astronote/(\d{4}-\d+)", str(link))
            if id_match and id_match.group(1) not in link_ids:
                link_ids.append(id_match.group(1))
        for note_id in link_ids:
            notes.append({
                "id": note_id,
                "title": f"AstroNote {note_id}",
                "link": f"{TNS_BASE_URL}/astronotes/astronote/{note_id}",
                "note_type": "",
                "released": "",
                "source_group": "",
                "coauthors": "",
                "keywords": [],
                "related_objects": [],
            })

    if not notes and not headings and unresolved_out is not None and text.strip():
        first_line = text.strip().splitlines()[0][:200]
        unresolved_out.append({
            "fingerprint": _fingerprint("page", text[:500]),
            "title": first_line,
            "released": "",
            "raw_url": "",
            "reason": "no_astronote_id",
        })

    notes.sort(key=lambda item: astronote_id_key(item["id"]), reverse=True)
    return notes


def parse_astronote_detail_text(text: str, note_id: str) -> dict | None:
    """解析 TinyFish 返回的 AstroNote 详情页 Markdown/文本。"""
    text = (text or "").replace("\r\n", "\n").strip()
    if not text:
        return None

    def _field(pattern: str) -> str:
        match = re.search(pattern, text, re.M)
        return match.group(1).strip() if match else ""

    date_m = re.search(r"(?m)^\s*(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s*$", text)
    date_raw = date_m.group(1).strip() if date_m else ""
    note_type = _field(r"^\s*Type:\s*(.+?)\s*$")
    bibcode = _field(r"^\s*Bibcode:\s*(.+?)\s*$")
    authors = _field(r"^\s*Authors:\s*(.+?)\s*$")
    source_group = _field(r"^\s*Source Group:\s*(.+?)\s*$")
    keywords_line = _field(r"^\s*Keywords:\s*(.+?)\s*$")
    keywords = [] if keywords_line.lower() in ("", "none") else [
        item.strip() for item in keywords_line.split(",") if item.strip()
    ]

    lines = text.splitlines()
    authors_idx = next(
        (i for i, line in enumerate(lines) if line.strip().startswith("Authors:")),
        None,
    )
    title = ""
    if authors_idx is not None:
        i = authors_idx - 1
        while i >= 0 and not lines[i].strip():
            i -= 1
        title_parts = []
        while i >= 0:
            line = lines[i].strip()
            if not line:
                break
            if line.startswith(("Type:", "Bibcode:", "AstroNote", "DRAFT")) or re.match(
                r"^\d{4}-\d{2}-\d{2}", line
            ):
                break
            title_parts.append(line)
            i -= 1
        title = " ".join(reversed(title_parts)).strip()
    if not title:
        for line in lines:
            stripped = line.strip()
            if not stripped or stripped in ("DRAFT", "Comments", "## Comments"):
                continue
            if stripped.startswith((
                "Type:", "Bibcode:", "Authors:", "Source Group:", "Keywords:",
                "Abstract:", "Related Objects:", "Related Files:",
            )) or re.match(r"^(AstroNote\s+\d{4}-\d+|\d{4}-\d{2}-\d{2})", stripped):
                continue
            title = stripped
            break
    if not title:
        title = f"AstroNote {note_id}"

    abstract = ""
    abstract_m = re.search(r"(?m)^\s*Abstract:\s*(.*)$", text)
    if abstract_m:
        tail = abstract_m.group(1) + text[abstract_m.end():]
        end_m = re.search(r"(?m)^(?:Related Objects:|Related Files:|Comments\b|## Comments\b)", tail)
        if end_m:
            tail = tail[:end_m.start()]
        abstract = tail.strip()

    related_objects = []
    related_m = re.search(
        r"(?ms)^\s*Related Objects:\s*(.*?)(?=^\s*Related Files:|^\s*Comments\b|^\s*## Comments\b|\Z)",
        text,
    )
    if related_m:
        for line in related_m.group(1).splitlines():
            stripped = line.strip()
            if not stripped.startswith("|"):
                continue
            cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            if len(cells) < 2:
                continue
            first = cells[0].strip().lower()
            if first in ("", "catalog") or set(cells[0].replace(" ", "")) <= set("-: "):
                continue
            name = cells[1].strip()
            if not name or name.lower() in ("name", "catalog") or name in related_objects:
                continue
            related_objects.append(name)

    date_str = _format_released_date(date_raw)
    content = "\n".join([
        f"Title: {title}",
        f"Type: {note_type}",
        f"Authors: {authors}",
        f"Source Group: {source_group}",
        f"Keywords: {', '.join(keywords)}",
        f"Related Objects: {', '.join(related_objects)}",
        f"Abstract: {abstract}",
    ])
    return {
        "id": note_id,
        "title": title,
        "date": date_str,
        "released": date_raw,
        "note_type": note_type,
        "bibcode": bibcode,
        "authors": authors,
        "source_group": source_group,
        "keywords": keywords,
        "related_objects": related_objects,
        "abstract": abstract,
        "body": abstract,
        "content": content,
        "link": f"{TNS_BASE_URL}/astronotes/astronote/{note_id}",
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


def get_astronotes_index(
    max_pages: int = 5,
    stop_at_id: str = "",
    unresolved_out=None,
) -> list[dict]:
    """获取最新 AstroNotes 列表，按需向后翻页直到遇到 stop_at_id。"""
    notes = []
    seen = set()
    stop_key = astronote_id_key(stop_at_id) if stop_at_id else None

    for page in range(max_pages):
        url = TNS_ASTRONOTES_URL if page == 0 else f"{TNS_ASTRONOTES_URL}?page={page}"
        if _tinyfish_enabled():
            item = _fetch_tinyfish(url)
            if item is None:
                break
            page_notes = parse_astronote_index_text(
                item.get("text", ""),
                item.get("links"),
                unresolved_out,
            )
        else:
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
    try:
        if _tinyfish_enabled():
            item = _fetch_tinyfish(url)
            if item is None:
                return None
            return parse_astronote_detail_text(item.get("text", ""), note_id)
        resp = _request_get(url)
        if resp is None:
            return None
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
