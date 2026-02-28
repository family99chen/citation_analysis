#!/usr/bin/env python3
"""
Google Scholar 引用分析工具
输入一组 citation_id，分析引用这些 paper 的所有 paper，
提取作者信息，筛选副教授及以上且引用 > 1000 的学术大佬。
结果以 JSON 增量保存，支持断点续跑。
"""

import os
import re
import json
import time
import logging
import argparse
import serpapi
from pathlib import Path
from datetime import datetime
from urllib.parse import urlparse, parse_qs

# ─────────────────────────────────── Config ───────────────────────────────────

API_KEY = os.environ.get(
    "SERPAPI_KEY",
    "2b7f0241c4106975462e8a8159cb7a3cd5ca0d48657547a678f00fc4b0d17551",
)
REQUEST_DELAY = 1.5
DEFAULT_OUTPUT = "results.json"
LOG_FILE = "scholar_analyzer.log"

logger = logging.getLogger("scholar")

# ─────────────────────────────────── Logging ──────────────────────────────────

def setup_logging(log_file: str = LOG_FILE):
    logger.setLevel(logging.DEBUG)
    fmt = logging.Formatter(
        "[%(asctime)s] %(levelname)-7s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)

    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(fmt)

    logger.addHandler(fh)
    logger.addHandler(ch)

# ──────────────────────────── Incremental JSON I/O ────────────────────────────

def load_results(path: str) -> list[dict]:
    p = Path(path)
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list):
                logger.info("加载已有结果文件 %s，已含 %d 篇论文", path, len(data))
                return data
        except (json.JSONDecodeError, OSError) as e:
            logger.warning("结果文件 %s 损坏，将重新创建: %s", path, e)
    return []


def save_results(results: list[dict], path: str):
    Path(path).write_text(
        json.dumps(results, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    logger.debug("结果已保存到 %s（共 %d 条）", path, len(results))


def get_analyzed_ids(results: list[dict]) -> set[str]:
    return {r["analyzed_paper_id"] for r in results}

# ───────────────────────────── Input Parsing ──────────────────────────────────

def parse_cites_id_from_url(url: str) -> str | None:
    """从 Google Scholar cited-by URL 中提取 cites_id。"""
    try:
        qs = parse_qs(urlparse(url).query)
        cites = qs.get("cites", [None])[0]
        return cites
    except Exception:
        return None


def parse_scholar_params_from_url(url: str) -> dict:
    """从 Scholar URL 提取会影响结果集的查询参数。"""
    try:
        qs = parse_qs(urlparse(url).query)
    except Exception:
        return {}
    params = {}
    for k in ("hl", "as_sdt", "sciodt", "as_ylo", "as_yhi", "scisbd", "filter"):
        if k in qs and qs[k]:
            params[k] = qs[k][0]
    return params


def load_paper_list(path: str) -> list[dict]:
    """
    加载论文列表。支持两种格式：

    1. JSON 文件（推荐）:
       [
         {"label": "...", "cites_id": "123", "url": "..."},
         {"label": "...", "citation_id": "AuthorID:ArticleID"}
       ]

    2. 纯文本（每行一个 citation_id 或 cites URL）:
       LSsXyncAAAAJ:9yKSN-GCB0IC
       https://scholar.google.com/scholar?cites=123456&...
    """
    text = Path(path).read_text(encoding="utf-8").strip()
    papers: list[dict] = []

    # JSON 格式
    if text.startswith("["):
        raw = json.loads(text)
        for entry in raw:
            paper: dict = {"label": entry.get("label", "")}
            if "cites_id" in entry:
                paper["cites_id"] = str(entry["cites_id"])
                if "url" in entry:
                    paper.update(parse_scholar_params_from_url(entry["url"]))
                # 允许在 JSON 中显式覆盖查询参数
                for k in ("hl", "as_sdt", "sciodt", "as_ylo", "as_yhi", "scisbd", "filter"):
                    if k in entry:
                        paper[k] = str(entry[k])
            elif "url" in entry:
                cid = parse_cites_id_from_url(entry["url"])
                if cid:
                    paper["cites_id"] = cid
                    paper.update(parse_scholar_params_from_url(entry["url"]))
            elif "citation_id" in entry:
                paper["citation_id"] = entry["citation_id"]
            else:
                logger.warning("跳过无效条目: %s", entry)
                continue
            papers.append(paper)
        return papers

    # 纯文本格式
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("http"):
            cid = parse_cites_id_from_url(line)
            if cid:
                p = {"cites_id": cid, "label": ""}
                p.update(parse_scholar_params_from_url(line))
                papers.append(p)
        else:
            if ":" in line and not line.isdigit():
                papers.append({"citation_id": line, "label": ""})
            else:
                papers.append({"cites_id": line, "label": ""})
    return papers


def get_paper_key(paper: dict) -> str:
    """返回用于去重和标识的唯一 key。"""
    return paper.get("cites_id") or paper.get("citation_id", "")

# ────────────────────────────── SerpAPI Helpers ───────────────────────────────

def _client() -> serpapi.Client:
    return serpapi.Client(api_key=API_KEY)


def get_citation_details(citation_id: str) -> dict:
    return dict(_client().search(
        engine="google_scholar_author",
        view_op="view_citation",
        citation_id=citation_id,
    ))


def extract_cites_id(citation_detail: dict) -> str | None:
    citation = citation_detail.get("citation", {})
    cid = citation.get("total_citations", {}).get("cited_by", {}).get("cites_id")
    if cid:
        return cid
    articles = citation.get("scholar_articles", [])
    if articles:
        return articles[0].get("cited_by", {}).get("cites_id")
    return None


def _search_with_retry(client: serpapi.Client, max_retries: int = 3, **params) -> dict:
    """带重试的 SerpAPI 请求。"""
    for attempt in range(1, max_retries + 1):
        try:
            resp = dict(client.search(**params))
            if "error" in resp and "hasn't returned any results" not in resp["error"]:
                logger.warning("  SerpAPI 返回错误 (尝试 %d/%d): %s", attempt, max_retries, resp["error"])
                if attempt < max_retries:
                    time.sleep(REQUEST_DELAY * 2)
                    continue
            return resp
        except Exception as e:
            logger.warning("  请求失败 (尝试 %d/%d): %s", attempt, max_retries, e)
            if attempt < max_retries:
                time.sleep(REQUEST_DELAY * 2)
            else:
                raise
    return {}


def get_citing_papers(cites_id: str, max_pages: int = 50, scholar_params: dict | None = None) -> list[dict]:
    client = _client()
    all_results: list[dict] = []
    start = 0
    per_page = 20
    scholar_params = dict(scholar_params or {})
    effective_params = dict(scholar_params)

    while start < max_pages * per_page:
        params = dict(
            engine="google_scholar",
            cites=cites_id,
            start=start,
            num=per_page,
            hl=effective_params.get("hl", "zh-CN"),
        )
        for k in ("as_sdt", "sciodt", "as_ylo", "as_yhi", "scisbd", "filter"):
            if effective_params.get(k) not in (None, ""):
                params[k] = effective_params[k]
        logger.debug("  请求参数: %s", {k: v for k, v in params.items() if k != "engine"})
        resp = _search_with_retry(client, **params)

        organic = resp.get("organic_results", [])
        if start == 0:
            # 第一页做稳健探测：同一 cites_id 在不同参数/缓存下可能返回规模差异较大
            def score(result: dict) -> tuple[int, int]:
                si = result.get("search_information", {})
                total = si.get("total_results")
                try:
                    total_i = int(total)
                except Exception:
                    total_i = 0
                return (total_i, len(result.get("organic_results", [])))

            probe_candidates = [
                dict(params),  # 当前参数
                {**params, "no_cache": True},  # 强制刷新
                {"engine": "google_scholar", "cites": cites_id, "start": 0, "num": per_page, "hl": "zh-CN", "as_sdt": "2005", "sciodt": "0,5"},
                {"engine": "google_scholar", "cites": cites_id, "start": 0, "num": per_page, "hl": "zh-CN", "as_sdt": "2005", "sciodt": "0,5", "no_cache": True},
                {"engine": "google_scholar", "cites": cites_id, "start": 0, "num": per_page, "hl": "en", "as_sdt": "2005", "sciodt": "0,5"},
            ]

            best_resp = resp
            best_params = params
            best_score = score(resp)
            for trial in probe_candidates[1:]:
                logger.debug("  第一页探测参数: %s", {k: v for k, v in trial.items() if k != "engine"})
                rr = _search_with_retry(client, **trial)
                s = score(rr)
                if s > best_score:
                    best_resp = rr
                    best_params = trial
                    best_score = s
            if best_resp is not resp:
                logger.info("  第一页探测选用更优结果: total=%s page=%d", best_score[0], best_score[1])
                resp = best_resp
                params = best_params
                effective_params = {k: v for k, v in best_params.items() if k in ("hl", "as_sdt", "sciodt", "as_ylo", "as_yhi", "scisbd", "filter")}
                organic = resp.get("organic_results", [])
        search_info = resp.get("search_information", {})
        total = search_info.get("total_results", "?")
        state = search_info.get("organic_results_state", "")
        logger.debug("  响应: total_results=%s, state=%s", total, state)

        if not organic:
            if "error" in resp:
                logger.warning("  API 返回错误: %s", resp["error"])
                # 翻页阶段偶发空页，强制 no_cache 再重试几次，避免中途截断
                if start > 0:
                    recovered = False
                    for retry_i in range(1, 4):
                        retry_params = dict(params)
                        retry_params["no_cache"] = True
                        logger.debug("  翻页空结果重试 %d/3: start=%d", retry_i, start)
                        rr = _search_with_retry(client, **retry_params)
                        oo = rr.get("organic_results", [])
                        if oo:
                            resp = rr
                            organic = oo
                            recovered = True
                            logger.info("  翻页重试恢复成功: start=%d, 恢复 %d 条", start, len(oo))
                            break
                        time.sleep(REQUEST_DELAY)
                    if recovered:
                        search_info = resp.get("search_information", {})
                        total = search_info.get("total_results", "?")
                        all_results.extend(organic)
                        logger.info("  已获取 %d / %s 篇引用论文...", len(all_results), total)
                        if "next" not in resp.get("serpapi_pagination", {}):
                            break
                        start += per_page
                        time.sleep(REQUEST_DELAY)
                        continue
            break
        all_results.extend(organic)
        logger.info("  已获取 %d / %s 篇引用论文...", len(all_results), total)
        if "next" not in resp.get("serpapi_pagination", {}):
            break
        start += per_page
        time.sleep(REQUEST_DELAY)
    return all_results


def get_author_profile(author_id: str) -> dict:
    return _search_with_retry(
        _client(),
        engine="google_scholar_author",
        author_id=author_id,
        hl="en",
    )

# ──────────────────────────── Position Detection ─────────────────────────────

POSITION_ASSOCIATE_PLUS = [
    "distinguished professor", "chair professor", "endowed professor",
    "chaired professor", "emeritus professor", "full professor",
    "tenured professor", "regents professor", "university professor",
    "associate professor", "professor",
    "dean", "provost", "chancellor", "president",
    "department head", "department chair",
]

POSITION_BELOW_ASSOCIATE = [
    "assistant professor", "postdoctoral", "postdoc", "post-doc",
    "phd student", "phd candidate", "doctoral student",
    "research associate", "research assistant", "research fellow",
    "lecturer", "instructor", "visiting scholar",
]


def detect_position(affiliations: str) -> tuple[str, bool]:
    """
    从 affiliations 字符串检测学术职称。
    返回 (职称, 是否副教授及以上)。
    """
    text = affiliations.lower()

    for title in POSITION_BELOW_ASSOCIATE:
        if title in text:
            return title.title(), False

    for title in POSITION_ASSOCIATE_PLUS:
        if title in text:
            return title.title(), True

    # "prof." / "Prof" 缩写
    if re.search(r'\bprof\.?\b', text):
        return "Professor", True

    # "director" 单独检测（避免 "art director" 之类误判）
    if re.search(r'\b(research\s+)?director\b', text):
        return "Director", True

    return "Unknown", False

# ─────────────────────── Author Metrics Extraction ────────────────────────────

def extract_author_metrics(profile: dict) -> dict:
    """从 author profile 中提取关键指标。"""
    cited_by = profile.get("cited_by", {})
    table = cited_by.get("table", [])

    metrics: dict = {"total_citations": 0, "h_index": 0, "i10_index": 0}
    for row in table:
        if "citations" in row:
            metrics["total_citations"] = row["citations"].get("all", 0)
        if "h_index" in row:
            metrics["h_index"] = row["h_index"].get("all", 0)
        if "i10_index" in row:
            metrics["i10_index"] = row["i10_index"].get("all", 0)

    author_info = profile.get("author", {})
    metrics["name"] = author_info.get("name", "Unknown")
    metrics["affiliations"] = author_info.get("affiliations", "")
    metrics["email"] = author_info.get("email", "")
    metrics["interests"] = [
        t.get("title", "") for t in author_info.get("interests", [])
    ]

    position, is_senior = detect_position(metrics["affiliations"])
    metrics["position"] = position
    metrics["is_senior_position"] = is_senior

    return metrics


def is_big_name(metrics: dict, min_citations: int = 1000) -> bool:
    """副教授及以上 且 引用 > min_citations。"""
    return metrics["is_senior_position"] and metrics["total_citations"] > min_citations

# ─────────────────── Extract authors per citing paper ─────────────────────────

def get_authors_for_paper(paper: dict) -> list[dict]:
    """提取单篇引用论文的作者列表（含 author_id）。"""
    authors = []
    for a in paper.get("publication_info", {}).get("authors", []):
        name = a.get("name", "").strip()
        if not name:
            continue
        aid = a.get("author_id")
        if not aid:
            link = a.get("link", "")
            if "user=" in link:
                aid = link.split("user=")[1].split("&")[0]
        authors.append({"name": name, "author_id": aid})
    return authors

# ───────────────────────────── Core Analysis ──────────────────────────────────

def analyze_paper(
    paper: dict,
    max_pages: int = 50,
    min_citations: int = 1000,
) -> dict | None:
    """
    完整分析一篇论文。paper 可包含:
      - cites_id: 直接提供（跳过 citation 详情查询，省一次 API）
      - citation_id: 通过 view_citation 先获取详情再提取 cites_id
    """
    paper_key = get_paper_key(paper)
    label = paper.get("label", "")
    logger.info("=" * 70)
    logger.info("开始分析: %s  %s", paper_key, f"({label})" if label else "")

    paper_title = ""
    paper_authors = ""
    paper_journal = ""
    cites_id = paper.get("cites_id")

    if cites_id:
        # 直接有 cites_id，跳过 citation 详情
        logger.info("[1/3] cites_id 已提供: %s，跳过论文详情查询", cites_id)
    else:
        # 通过 citation_id 查详情
        citation_id = paper.get("citation_id", "")
        logger.info("[1/3] 获取论文详情 (citation_id: %s)...", citation_id)
        citation_detail = get_citation_details(citation_id)
        citation = citation_detail.get("citation", {})
        paper_title = citation.get("title", "N/A")
        paper_authors = citation.get("authors", "N/A")
        paper_journal = citation.get("journal", "N/A")
        logger.info("  标题: %s", paper_title)
        logger.info("  作者: %s", paper_authors)
        logger.info("  期刊: %s", paper_journal)
        time.sleep(REQUEST_DELAY)

        cites_id = extract_cites_id(citation_detail)
        if not cites_id:
            logger.warning("  未找到 cites_id，跳过")
            return None
        total = citation.get("total_citations", {}).get("cited_by", {}).get("total", "?")
        logger.info("  cites_id: %s  (总被引: %s)", cites_id, total)

    # Step 2: 获取引用论文
    logger.info("[2/3] 获取引用论文（最多 %d 页）...", max_pages)
    scholar_params = {k: paper.get(k) for k in ("hl", "as_sdt", "sciodt", "as_ylo", "as_yhi", "scisbd", "filter")}
    citing_papers = get_citing_papers(cites_id, max_pages=max_pages, scholar_params=scholar_params)
    logger.info("  共获取 %d 篇引用论文", len(citing_papers))

    # Step 3: 收集 unique author_id，批量查询
    logger.info("[3/3] 分析引用论文中的作者...")
    author_id_set: set[str] = set()
    paper_authors_map: dict[int, list[dict]] = {}

    for idx, cp in enumerate(citing_papers):
        authors = get_authors_for_paper(cp)
        paper_authors_map[idx] = authors
        for a in authors:
            if a["author_id"]:
                author_id_set.add(a["author_id"])

    logger.info("  共 %d 位唯一作者有 Scholar 主页，开始逐一查询...", len(author_id_set))

    author_cache: dict[str, dict] = {}
    big_name_ids: set[str] = set()
    for i, aid in enumerate(author_id_set, 1):
        try:
            profile = get_author_profile(aid)
            metrics = extract_author_metrics(profile)
            author_cache[aid] = metrics
            if is_big_name(metrics, min_citations):
                big_name_ids.add(aid)
                logger.info(
                    "  [%d/%d] ★ 大佬: %s | %s | %s | 引用: %d | h-index: %d",
                    i, len(author_id_set),
                    metrics["name"], metrics["position"],
                    metrics["affiliations"], metrics["total_citations"],
                    metrics["h_index"],
                )
            else:
                if metrics["total_citations"] > min_citations and not metrics["is_senior_position"]:
                    logger.debug(
                        "  [%d/%d] 引用 %d 但职称「%s」不符: %s (%s)",
                        i, len(author_id_set), metrics["total_citations"],
                        metrics["position"], metrics["name"], metrics["affiliations"],
                    )
                if i % 30 == 0:
                    logger.info("  [%d/%d] 进度...", i, len(author_id_set))
        except Exception as e:
            logger.error("  [%d/%d] 查询 author %s 失败: %s", i, len(author_id_set), aid, e)
        time.sleep(REQUEST_DELAY)

    # 构建输出：只保留含大佬作者的 citing paper
    citing_papers_with_big_names: list[dict] = []
    for idx, cp in enumerate(citing_papers):
        paper_big_names = []
        for a in paper_authors_map[idx]:
            aid = a["author_id"]
            if aid and aid in big_name_ids:
                paper_big_names.append(author_cache[aid])

        if paper_big_names:
            citing_papers_with_big_names.append({
                "citing_paper_id": cp.get("result_id", ""),
                "citing_paper_title": cp.get("title", ""),
                "citing_paper_link": cp.get("link", ""),
                "citing_paper_summary": cp.get("publication_info", {}).get("summary", ""),
                "big_name_authors": paper_big_names,
            })

    logger.info(
        "分析完成: %d 篇引用论文中有 %d 篇包含大佬作者（共 %d 位大佬）",
        len(citing_papers), len(citing_papers_with_big_names), len(big_name_ids),
    )

    return {
        "analyzed_paper_id": paper_key,
        "analyzed_paper_label": label,
        "analyzed_paper_title": paper_title,
        "analyzed_paper_authors": paper_authors,
        "analyzed_paper_journal": paper_journal,
        "cites_id": cites_id,
        "total_citing_papers_fetched": len(citing_papers),
        "big_name_count": len(big_name_ids),
        "citing_papers_with_big_names": citing_papers_with_big_names,
        "analyzed_at": datetime.now().isoformat(),
    }

# ──────────────────────────────── CLI Entry ───────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Google Scholar 引用分析 - 找出引用你论文的学术大佬（副教授及以上 + 引用>1000）"
    )
    parser.add_argument(
        "inputs", nargs="*",
        help="cites_id / citation_id / Google Scholar URL（可混合）",
    )
    parser.add_argument(
        "-f", "--file",
        help="从 JSON 或文本文件读取论文列表（推荐 papers.json）",
    )
    parser.add_argument(
        "--max-pages", type=int, default=50,
        help="每篇论文最多获取引用页数（每页10条，默认50）",
    )
    parser.add_argument(
        "--min-citations", type=int, default=1000,
        help="大佬引用数阈值（默认1000）",
    )
    parser.add_argument(
        "-o", "--output", default=DEFAULT_OUTPUT,
        help=f"输出 JSON 文件路径（默认 {DEFAULT_OUTPUT}，支持增量更新）",
    )
    parser.add_argument(
        "--log-file", default=LOG_FILE,
        help=f"日志文件路径（默认 {LOG_FILE}）",
    )
    parser.add_argument(
        "--delay", type=float, default=1.5,
        help="API 请求间隔秒数（默认1.5）",
    )

    args = parser.parse_args()

    global REQUEST_DELAY
    REQUEST_DELAY = args.delay

    setup_logging(args.log_file)

    # ── 收集论文列表 ──
    papers: list[dict] = []

    # 从文件加载
    if args.file:
        papers.extend(load_paper_list(args.file))

    # 从命令行参数加载
    for raw in (args.inputs or []):
        if raw.startswith("http"):
            cid = parse_cites_id_from_url(raw)
            if cid:
                p = {"cites_id": cid, "label": ""}
                p.update(parse_scholar_params_from_url(raw))
                papers.append(p)
            else:
                logger.warning("无法从 URL 提取 cites_id: %s", raw)
        elif ":" in raw and not raw.isdigit():
            papers.append({"citation_id": raw, "label": ""})
        else:
            papers.append({"cites_id": raw, "label": ""})

    if not papers:
        parser.print_help()
        print("\n用法示例:")
        print("  python main.py -f papers.json")
        print("  python main.py 16596306561613591558 2021173985283548498")
        print('  python main.py "https://scholar.google.com/scholar?cites=123&..."')
        print("  python main.py LSsXyncAAAAJ:9yKSN-GCB0IC  (citation_id 格式)")
        return

    # ── 增量：跳过已分析的 ──
    results = load_results(args.output)
    done_ids = get_analyzed_ids(results)

    pending = [p for p in papers if get_paper_key(p) not in done_ids]
    if len(pending) < len(papers):
        logger.info(
            "共 %d 篇论文，其中 %d 篇已分析过，本次处理 %d 篇",
            len(papers), len(papers) - len(pending), len(pending),
        )
    else:
        logger.info("共 %d 篇论文待分析", len(pending))

    # ── 逐篇分析 ──
    for i, p in enumerate(pending, 1):
        logger.info("─── 进度 %d/%d ───", i, len(pending))
        try:
            result = analyze_paper(p, max_pages=args.max_pages, min_citations=args.min_citations)
            if result:
                results.append(result)
                save_results(results, args.output)
                logger.info("已增量保存到 %s", args.output)
        except Exception as e:
            logger.error("分析 %s 时发生错误: %s", get_paper_key(p), e, exc_info=True)

    # ── 总结 ──
    logger.info("=" * 70)
    logger.info("全部分析完成，结果文件: %s", args.output)
    total_big = sum(r.get("big_name_count", 0) for r in results)
    total_citing = sum(
        len(r.get("citing_papers_with_big_names", []))
        for r in results
    )
    logger.info("汇总: %d 篇论文 | %d 位大佬 | %d 篇含大佬的引用论文", len(results), total_big, total_citing)


if __name__ == "__main__":
    main()
