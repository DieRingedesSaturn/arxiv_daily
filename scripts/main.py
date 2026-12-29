"""
ArXiv Daily Tracker - 主入口编排脚本。

用法:
    python scripts/main.py                  # 运行全部任务
    python scripts/main.py --task arxiv     # 仅运行 ArXiv
    python scripts/main.py --task atel      # 仅运行 ATel
    python scripts/main.py --task astronotes # 仅运行 TNS AstroNotes
    python scripts/main.py --task arxiv --backfill-start 2026-08-01 --backfill-end 2026-08-10
"""
import os
import json
import time
import datetime
import argparse
import re

from config import (
    ATELS_DIR, POSTS_DIR, STATE_FILE, ARXIV_STATE_FILE,
    ASTRONOTES_STATE_FILE,
)
from utils import logger
from arxiv_manager import (
    get_new_arxiv_papers, get_arxiv_papers_for_date, keyword_pre_filter,
    ai_relevance_check, ai_summarize_short,
)
from atel_manager import (
    get_latest_atel_info_from_rss, fetch_atel_detail, ai_summarize_atel,
)
from astronote_manager import (
    get_astronotes_index, fetch_astronote_detail,
    ai_summarize_astronote, astronote_id_key,
)
from site_generator import (
    generate_obsidian_note, update_weekly_atel,
    update_source_atel, update_weekly_astronotes, update_indexes,
)


def _notify_file_path():
    return os.environ.get("ATEL_NOTIFY_FILE", ".cache/atel_notify.json")


def _notify_item(obj, analysis, source):
    return {
        "source": source,
        "id": obj["id"],
        "title": obj["title"],
        "link": obj["link"],
        "date": obj.get("date", ""),
        "score": analysis["score"],
        "object_name": analysis.get("object_name", "Unknown"),
        "classification": analysis.get("classification", "Other"),
        "summary_md": analysis["summary_md"],
    }


def _write_json_atomic(path, data):
    """原子写入 JSON，避免中途失败留下半个文件。"""
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def _write_notify_payload(payload):
    _write_json_atomic(_notify_file_path(), payload)


def _save_atel_notify_payload(new_atels):
    """保存本次新增 ATel 供飞书推送步骤读取。"""
    payload = [
        _notify_item(item["obj"], item["analysis"], "ATel")
        for item in new_atels
    ]
    _write_notify_payload(payload)


def _append_astronote_notify_payload(new_notes):
    """把新增 TNS AstroNote 追加到飞书推送数据中。"""
    notify_file = _notify_file_path()
    existing = []
    if os.path.exists(notify_file):
        try:
            with open(notify_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                existing = data
        except (OSError, ValueError):
            existing = []
    existing_keys = {
        (item.get("source"), str(item.get("id")))
        for item in existing if isinstance(item, dict)
    }
    for item in new_notes:
        notify_item = _notify_item(item["obj"], item["analysis"], "TNS AstroNote")
        key = (notify_item["source"], str(notify_item["id"]))
        if key in existing_keys:
            continue
        existing.append(notify_item)
        existing_keys.add(key)
    _write_notify_payload(existing)


def _collect_written_ids(pattern: str) -> set:
    """扫描已生成的周报，获取已经写入文件的条目编号。"""
    ids = set()
    if not os.path.isdir(ATELS_DIR):
        return ids
    regex = re.compile(pattern, re.M)
    for name in os.listdir(ATELS_DIR):
        if not name.endswith(".md") or "-W" not in name:
            continue
        try:
            with open(os.path.join(ATELS_DIR, name), "r", encoding="utf-8") as f:
                content = f.read()
        except OSError:
            continue
        for match in regex.finditer(content):
            ids.add(match.group(1))
    return ids


def run_atel_task():
    """执行 ATel 同步、分析与存储任务。"""
    os.makedirs(ATELS_DIR, exist_ok=True)
    try:
        _save_atel_notify_payload([])
    except Exception as error:
        logger.warning(f"初始化飞书待推送数据失败: {error}")

    try:
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE, 'r', encoding='utf-8') as f:
                state = json.load(f)
        else:
            state = {'last_id': 0, 'pending_ids': []}
    except Exception as error:
        logger.error(f"读取 ATel 状态失败，使用默认状态: {error}")
        state = {'last_id': 0, 'pending_ids': []}

    last_id = int(state.get('last_id', 0))
    pending_ids = {
        int(aid) for aid in state.get('pending_ids', [])
        if isinstance(aid, int) or str(aid).isdigit()
    }

    logger.info(
        f"正在同步 ATel (上次记录 ID: {last_id}, "
        f"待重试: {len(pending_ids)})..."
    )
    try:
        rss_data = get_latest_atel_info_from_rss() or {}
    except Exception as error:
        logger.error(f"获取 ATel RSS 异常: {error}")
        rss_data = {}
    max_rss_id = max(rss_data.keys()) if rss_data else last_id
    ids_to_process = sorted(
        pending_ids | set(range(last_id + 1, max_rss_id + 1))
    )

    written_atel_ids = {
        int(value)
        for value in _collect_written_ids(r'^### \[\d+\] \| ATel (\d+):')
        if str(value).isdigit()
    }
    current_last = last_id
    remaining_pending = set(pending_ids)
    failed_ids = set()
    new_atels = []

    for aid in ids_to_process:
        remaining_pending.discard(aid)
        if aid in written_atel_ids:
            logger.info(f"  ATel {aid} 已存在于周报，跳过重复 AI 处理。")
            current_last = max(current_last, aid)
            state['last_id'] = current_last
            state['pending_ids'] = sorted(remaining_pending | failed_ids)
            try:
                _write_json_atomic(STATE_FILE, state)
            except Exception as error:
                logger.error(f"保存 ATel 状态失败: {error}")
            continue

        detail = None
        for retry in range(2):
            try:
                detail = fetch_atel_detail(aid)
            except Exception as error:
                logger.warning(f"抓取 ATel {aid} 异常 ({retry + 1}/2): {error}")
                detail = None
            if detail:
                break
            time.sleep(5)

        if not detail:
            logger.warning(f"无法抓取 ATel {aid}，加入待重试队列。")
            failed_ids.add(aid)
        else:
            logger.info(f"  -> 分析 ATel {aid}: {detail['title'][:40]}...")
            try:
                ans = ai_summarize_atel(detail)
            except Exception as error:
                logger.warning(f"ATel {aid} AI 分析异常: {error}")
                ans = None
            if ans:
                item = {'obj': detail, 'analysis': ans}
                try:
                    update_weekly_atel([item])
                except Exception as error:
                    logger.error(f"保存 ATel {aid} 到周报失败: {error}")
                    failed_ids.add(aid)
                else:
                    new_atels.append(item)
                    try:
                        update_source_atel([item])
                    except Exception as error:
                        logger.warning(
                            f"更新 ATel {aid} 源追踪失败，周报已保存，继续处理: {error}"
                        )
                    try:
                        _save_atel_notify_payload(new_atels)
                    except Exception as error:
                        logger.warning(f"更新飞书待推送数据失败: {error}")
            else:
                logger.warning(f"ATel {aid} 分析失败，加入待重试队列。")
                failed_ids.add(aid)

        current_last = max(current_last, aid)
        state['last_id'] = current_last
        state['pending_ids'] = sorted(remaining_pending | failed_ids)
        try:
            _write_json_atomic(STATE_FILE, state)
        except Exception as error:
            logger.error(f"保存 ATel 状态失败: {error}")

    try:
        update_indexes(arxiv_files_updated=False)
    except Exception as error:
        logger.warning(f"更新 ATel 索引失败: {error}")


def _merge_unresolved_state(state, unresolved_entries):
    """合并无法提取编号的条目，记录次数和时间以便排查。"""
    existing = {}
    for item in state.get("unresolved", []):
        if isinstance(item, dict) and item.get("fingerprint"):
            existing[item["fingerprint"]] = dict(item)

    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    for item in unresolved_entries or []:
        if not isinstance(item, dict):
            continue
        fingerprint = item.get("fingerprint")
        if not fingerprint:
            continue
        if fingerprint in existing:
            existing[fingerprint]["seen_count"] = (
                int(existing[fingerprint].get("seen_count", 0)) + 1
            )
            existing[fingerprint]["last_seen"] = now
        else:
            record = dict(item)
            record["seen_count"] = 1
            record["first_seen"] = now
            record["last_seen"] = now
            existing[fingerprint] = record

    if existing:
        state["unresolved"] = list(existing.values())[-50:]
    else:
        state.pop("unresolved", None)


def run_astronotes_task():
    """执行 TNS AstroNotes 增量同步、分析与存储任务。"""
    os.makedirs(ATELS_DIR, exist_ok=True)

    try:
        if os.path.exists(ASTRONOTES_STATE_FILE):
            with open(ASTRONOTES_STATE_FILE, "r", encoding="utf-8") as f:
                state = json.load(f)
        else:
            state = {"last_id": "", "pending_ids": []}
    except Exception as error:
        logger.error(f"读取 AstroNotes 状态失败，使用默认状态: {error}")
        state = {"last_id": "", "pending_ids": []}

    last_id = str(state.get("last_id", "") or "").strip()
    pending_ids = {
        str(nid).strip() for nid in state.get("pending_ids", [])
        if str(nid).strip()
    }

    if not last_id and not pending_ids:
        unresolved = []
        try:
            notes = get_astronotes_index(max_pages=1, unresolved_out=unresolved)
        except Exception as error:
            logger.error(f"获取 TNS AstroNotes 列表异常: {error}")
            notes = []
        if not notes:
            if unresolved:
                state = {"last_id": "", "pending_ids": []}
                _merge_unresolved_state(state, unresolved)
                try:
                    _write_json_atomic(ASTRONOTES_STATE_FILE, state)
                except Exception as error:
                    logger.error(f"保存 AstroNotes 未解析状态失败: {error}")
                logger.warning(
                    f"TNS 列表未能提取有效编号，已记录 {len(unresolved)} 条未解析内容。"
                )
            else:
                logger.warning("无法获取 TNS AstroNotes 列表，跳过本轮。")
            return
        latest = max(notes, key=lambda n: astronote_id_key(n["id"]))
        state = {"last_id": latest["id"], "pending_ids": []}
        if unresolved:
            _merge_unresolved_state(state, unresolved)
            logger.warning(
                f"TNS 列表有 {len(unresolved)} 条内容未能提取编号，已记录到 unresolved。"
            )
        try:
            _write_json_atomic(ASTRONOTES_STATE_FILE, state)
        except Exception as error:
            logger.error(f"保存 AstroNotes 基线状态失败: {error}")
        logger.info(f"首次同步 TNS AstroNotes，记录基线 ID: {latest['id']}")
        return

    last_key = astronote_id_key(last_id) if last_id else (0, 0)
    unresolved = []
    try:
        index_notes = (
            get_astronotes_index(
                max_pages=5,
                stop_at_id=last_id,
                unresolved_out=unresolved,
            )
            if last_id else []
        )
    except Exception as error:
        logger.error(f"获取 TNS AstroNotes 列表异常: {error}")
        index_notes = []

    if unresolved:
        _merge_unresolved_state(state, unresolved)
        logger.warning(
            f"TNS 列表有 {len(unresolved)} 条内容未能提取编号，已记录到 unresolved。"
        )
        try:
            _write_json_atomic(ASTRONOTES_STATE_FILE, state)
        except Exception as error:
            logger.error(f"保存 AstroNotes 未解析状态失败: {error}")

    new_ids = {
        note["id"] for note in index_notes
        if astronote_id_key(note["id"]) > last_key
    }
    ids_to_process = sorted(pending_ids | new_ids, key=astronote_id_key)

    if not ids_to_process:
        logger.info("没有新的 TNS AstroNote。")
        return

    written_note_ids = _collect_written_ids(
        r'^### \[\d+\] \| TNS AstroNote ([\d-]+):'
    )
    logger.info(
        f"正在同步 TNS AstroNotes (待处理: {len(ids_to_process)}, "
        f"上次记录 ID: {last_id or '无'})..."
    )
    current_last = last_id
    remaining_pending = set(pending_ids)
    failed_ids = set()

    for note_id in ids_to_process:
        remaining_pending.discard(note_id)
        if note_id in written_note_ids:
            logger.info(f"  AstroNote {note_id} 已存在于周报，跳过重复 AI 处理。")
        else:
            detail = None
            try:
                detail = fetch_astronote_detail(note_id)
            except Exception as error:
                logger.warning(f"抓取 AstroNote {note_id} 异常: {error}")
                detail = None
            if not detail:
                logger.warning(f"无法抓取 AstroNote {note_id}，加入待重试队列。")
                failed_ids.add(note_id)
            else:
                logger.info(f"  -> 分析 AstroNote {note_id}: {detail['title'][:40]}...")
                try:
                    ans = ai_summarize_astronote(detail)
                except Exception as error:
                    logger.warning(f"AstroNote {note_id} AI 分析异常: {error}")
                    ans = None
                if ans:
                    item = {"obj": detail, "analysis": ans}
                    try:
                        update_weekly_astronotes([item])
                    except Exception as error:
                        logger.error(f"保存 AstroNote {note_id} 到周报失败: {error}")
                        failed_ids.add(note_id)
                    else:
                        try:
                            _append_astronote_notify_payload([item])
                        except Exception as error:
                            logger.warning(f"更新 AstroNote 飞书待推送数据失败: {error}")
                else:
                    logger.warning(f"AstroNote {note_id} 分析失败，加入待重试队列。")
                    failed_ids.add(note_id)

        if current_last:
            current_last = max(current_last, note_id, key=astronote_id_key)
        else:
            current_last = note_id
        state["last_id"] = current_last
        state["pending_ids"] = sorted(
            remaining_pending | failed_ids,
            key=astronote_id_key,
        )
        try:
            _write_json_atomic(ASTRONOTES_STATE_FILE, state)
        except Exception as error:
            logger.error(f"保存 AstroNotes 状态失败: {error}")

    try:
        update_indexes(arxiv_files_updated=False)
    except Exception as error:
        logger.warning(f"更新 AstroNotes 索引失败: {error}")


def _resolve_arxiv_target_date(papers, requested_date=None):
    """优先使用显式日期，否则采用 Atom feed 的正式公告日期。"""
    if requested_date is not None:
        return requested_date

    announcement_dates = {
        paper.announcement_date
        for paper in papers
        if getattr(paper, 'announcement_date', None) is not None
    }
    if len(announcement_dates) == 1:
        target_date = announcement_dates.pop()
        logger.info(f"使用 arXiv feed 公告日期生成日报: {target_date}")
        return target_date
    if len(announcement_dates) > 1:
        raise ValueError(
            "arXiv feed 同时包含多个公告日期，拒绝写入单个日报: "
            + ", ".join(str(date) for date in sorted(announcement_dates))
        )

    # 搜索 API 回退没有公告日期字段，保留旧行为作为降级路径。
    return datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=1)


def run_arxiv_task(target_date=None, backfill_date=None):
    """执行 ArXiv 论文获取、评估与总结任务。"""
    os.makedirs(POSTS_DIR, exist_ok=True)

    if os.path.exists(ARXIV_STATE_FILE):
        with open(ARXIV_STATE_FILE, 'r') as f:
            arxiv_state = json.load(f)
    else:
        arxiv_state = {'processed_ids': []}

    processed_ids = set(arxiv_state.get('processed_ids', []))
    if backfill_date is not None:
        raw_papers = get_arxiv_papers_for_date(
            backfill_date,
            processed_ids,
            max_results=200,
        )
    else:
        raw_papers = get_new_arxiv_papers(processed_ids, max_results=200)
    candidates = keyword_pre_filter(raw_papers)

    if not raw_papers:
        logger.info("没有发现需要分析的新论文。")
        try:
            update_indexes(arxiv_files_updated=True)
        except Exception as error:
            logger.warning(f"更新 arXiv 索引失败: {error}")
        return

    target_date = _resolve_arxiv_target_date(raw_papers, target_date)

    # 初始已完成集合：所有未通过关键词初筛的论文
    candidate_entry_ids = {p.entry_id.replace("http://", "https://") for p in candidates}
    finished_ids = {
        p.entry_id.replace("http://", "https://") for p in raw_papers 
        if p.entry_id.replace("http://", "https://") not in candidate_entry_ids
    }

    if candidates:
        logger.info(f"正在使用 Lite 模型为 {len(candidates)} 篇候选论文进行初筛打分...")
        scored_successfully = []
        for p in candidates:
            p_id = p.entry_id.replace("http://", "https://")
            try:
                ans = ai_relevance_check(p)
            except Exception as error:
                logger.warning(
                    f"  [Failed] 论文评分异常，继续处理后续论文: {p.title[:30]}...: {error}"
                )
                ans = None
            if ans and ans.get('one_sentence_summary') != "解析失败":
                score = ans.get('score', 0)
                scored_successfully.append({'paper': p, 'analysis': ans, 'score': score})
                # 如果分值低，它不需要摘要，直接标记为完成
                if score < 6:
                    finished_ids.add(p_id)
            else:
                logger.warning(f"  [Failed] 论文评分解析失败，稍后重试: {p.title[:30]}...")
            time.sleep(4.0)

        scored_successfully.sort(key=lambda x: x['score'], reverse=True)
        high_score, low_score = [], []

        logger.info("开始生成论文摘要 (高分优先，尝试使用 Flash 模型)...")
        for item in scored_successfully:
            score, p, ans = item['score'], item['paper'], item['analysis']
            p_id = p.entry_id.replace("http://", "https://")

            if score >= 6:
                logger.info(f"  -> [{score}分] {p.title[:30]}...")
                try:
                    summary = ai_summarize_short(p, ans)
                except Exception as error:
                    logger.warning(
                        f"  [Failed] 摘要生成异常，继续处理后续论文: {p.title[:30]}...: {error}"
                    )
                    summary = f"摘要生成失败: {error}"
                if not summary.startswith("摘要生成失败"):
                    high_score.append({
                        'paper': p, 'analysis': ans,
                        'summary': summary,
                    })
                    finished_ids.add(p_id)
                else:
                    logger.warning(f"  [Failed] 摘要生成失败，稍后重试: {p.title[:30]}...")
                time.sleep(4.5)
            else:
                # 低分论文已经在上面标记为 finished 了，这里只需加入列表供生成笔记使用
                low_score.append({'paper': p, 'analysis': ans})

        # 仅在有成功解析的论文时才生成笔记
        if high_score or low_score:
            note_ids = {
                item['paper'].entry_id.replace("http://", "https://")
                for item in high_score + low_score
            }
            try:
                generate_obsidian_note(high_score, low_score, target_date)
            except Exception as error:
                logger.error(f"生成 arXiv 日报失败，本次成功项将在下次重试: {error}")
                finished_ids -= note_ids
        else:
            logger.warning("本次运行未产生任何成功解析的论文。")

    # 更新并持久化状态
    arxiv_state['processed_ids'] = sorted(
        list(processed_ids | finished_ids), reverse=True
    )[:1000]
    try:
        _write_json_atomic(ARXIV_STATE_FILE, arxiv_state)
    except Exception as error:
        logger.error(f"保存 arXiv 状态失败: {error}")

    try:
        update_indexes(arxiv_files_updated=True)
    except Exception as error:
        logger.warning(f"更新 arXiv 索引失败: {error}")


def _parse_cli_date(value):
    try:
        return datetime.datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            f"日期必须为 YYYY-MM-DD: {value}"
        ) from error


def _iter_date_range(start_date, end_date):
    if end_date < start_date:
        raise ValueError("回填结束日期不能早于开始日期")
    current_date = start_date
    while current_date <= end_date:
        yield current_date
        current_date += datetime.timedelta(days=1)


def run_arxiv_backfill(start_date, end_date):
    """逐日回填缺失日报，已有文件不覆盖。"""
    for target_date in _iter_date_range(start_date, end_date):
        output_path = os.path.join(
            POSTS_DIR,
            f"Arxiv_Summary_{target_date:%Y-%m-%d}.md",
        )
        if os.path.exists(output_path):
            logger.info(f"日报已存在，跳过回填: {output_path}")
            continue
        run_arxiv_task(target_date=target_date, backfill_date=target_date)
        if target_date < end_date:
            # 历史 search API 对连续查询的窗口限流比最低三秒间隔更严格。
            time.sleep(60)


def main():
    parser = argparse.ArgumentParser(description="ArXiv Daily Tracker")
    parser.add_argument(
        '--date',
        type=_parse_cli_date,
        help="仅覆盖正常日更的输出日期 (YYYY-MM-DD)，不用于历史检索",
    )
    parser.add_argument(
        '--backfill-start',
        type=_parse_cli_date,
        help="历史回填开始日期 (YYYY-MM-DD)",
    )
    parser.add_argument(
        '--backfill-end',
        type=_parse_cli_date,
        help="历史回填结束日期 (YYYY-MM-DD，含当日)",
    )
    parser.add_argument(
        '--task',
        choices=['arxiv', 'atel', 'astronotes', 'all'],
        default='all',
        help="执行的任务类型",
    )
    args = parser.parse_args()

    backfill_requested = (
        args.backfill_start is not None or args.backfill_end is not None
    )
    if backfill_requested:
        if args.backfill_start is None or args.backfill_end is None:
            parser.error("--backfill-start 和 --backfill-end 必须同时提供")
        if args.task != 'arxiv':
            parser.error("历史回填必须显式指定 --task arxiv")
        if args.date is not None:
            parser.error("历史回填不能与 --date 同时使用")
        try:
            run_arxiv_backfill(args.backfill_start, args.backfill_end)
        except ValueError as error:
            parser.error(str(error))
        return

    tasks = []
    if args.task in ['atel', 'all']:
        tasks.append(('atel', run_atel_task))
    if args.task in ['astronotes', 'all']:
        tasks.append(('astronotes', run_astronotes_task))
    if args.task in ['arxiv', 'all']:
        tasks.append(('arxiv', lambda: run_arxiv_task(args.date)))

    failures = []
    for name, task_func in tasks:
        try:
            task_func()
        except Exception as error:
            logger.error(f"{name} 任务异常: {error}")
            failures.append(name)

    if failures:
        raise RuntimeError(
            "以下任务发生异常，但其余任务已继续执行: " + ", ".join(failures)
        )


if __name__ == "__main__":
    main()
