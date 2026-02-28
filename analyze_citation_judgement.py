#!/usr/bin/env python3
"""
从 results.json 中读取“引用目标论文且含大佬作者”的论文，下载并分析其引用语境，
再调用 LLM 生成该论文对目标论文的评价。

用法示例:
  python analyze_citation_judgement.py \
    --input results.json \
    --output citation_judgement.json \
    --download-dir downloads

环境变量:
  ZHIZENGZENG_API_KEY   智增增 API Key
  ZHIZENGZENG_BASE_URL  默认 https://api.zhizengzeng.com/v1
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader


LOGGER = logging.getLogger("citation_judgement")
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36"
)


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="[%(asctime)s] %(levelname)-7s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def read_results(path: str) -> list[dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("results.json 必须是 list")
    return data


def sanitize_filename(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", name).strip("_")[:150] or "paper"


def extract_text_from_pdf(pdf_path: Path) -> str:
    reader = PdfReader(str(pdf_path))
    chunks: list[str] = []
    for page in reader.pages[:60]:
        txt = page.extract_text() or ""
        if txt.strip():
            chunks.append(txt)
    return "\n".join(chunks)


def html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = soup.get_text("\n")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines)


def resolve_candidate_urls(link: str) -> list[str]:
    urls = [link]
    if "arxiv.org/abs/" in link:
        urls.insert(0, link.replace("/abs/", "/pdf/") + ".pdf")
    if "openreview.net/forum?id=" in link:
        urls.insert(0, link.replace("/forum?id=", "/pdf?id="))
    return urls


def fetch_paper_content(link: str, download_dir: Path, paper_id: str) -> tuple[str, str]:
    """
    返回: (source_type, text)
    source_type: pdf | html | none
    """
    headers = {"User-Agent": USER_AGENT}

    for url in resolve_candidate_urls(link):
        try:
            resp = requests.get(url, headers=headers, timeout=40, allow_redirects=True)
        except Exception:
            continue

        ctype = (resp.headers.get("Content-Type") or "").lower()
        is_pdf = url.lower().endswith(".pdf") or "application/pdf" in ctype
        if is_pdf and resp.status_code == 200 and resp.content:
            filename = sanitize_filename(f"{paper_id}.pdf")
            pdf_path = download_dir / filename
            pdf_path.write_bytes(resp.content)
            text = extract_text_from_pdf(pdf_path)
            if text.strip():
                return "pdf", text

        if resp.status_code == 200 and "text/html" in ctype:
            text = html_to_text(resp.text)
            if text.strip():
                return "html", text

    return "none", ""


def target_keywords(target_title: str) -> list[str]:
    words = re.findall(r"[a-zA-Z0-9][a-zA-Z0-9\\-]{2,}", target_title.lower())
    stop = {
        "with", "from", "for", "and", "the", "of", "toward", "towards",
        "using", "based", "review", "survey", "approach", "method",
    }
    keep = [w for w in words if w not in stop]
    return keep[:8]


def find_reference_snippets(text: str, target_title: str, max_snippets: int = 8) -> list[str]:
    if not text:
        return []

    snippets: list[str] = []
    lower = text.lower()
    kws = target_keywords(target_title)

    # 1) 尝试匹配标题关键词附近窗口
    if kws:
        pattern = re.compile("|".join(re.escape(k) for k in kws), re.IGNORECASE)
        for m in pattern.finditer(text):
            start = max(0, m.start() - 180)
            end = min(len(text), m.end() + 220)
            frag = text[start:end].replace("\n", " ")
            if len(frag) > 60:
                snippets.append(frag)
            if len(snippets) >= max_snippets:
                break

    # 2) 回退：抽取 references 段落的一部分
    if not snippets:
        refs_idx = lower.find("references")
        if refs_idx == -1:
            refs_idx = lower.find("bibliography")
        if refs_idx != -1:
            frag = text[refs_idx: refs_idx + 5000]
            lines = [ln.strip() for ln in frag.splitlines() if len(ln.strip()) > 30]
            snippets.extend(lines[:max_snippets])

    return snippets[:max_snippets]


def build_prompt(
    analyzed_paper_id: str,
    analyzed_paper_title: str,
    citing_title: str,
    citing_summary: str,
    source_type: str,
    snippets: list[str],
) -> str:
    snip_text = "\n".join(f"- {s}" for s in snippets) if snippets else "- 未定位到明确片段"
    return f"""你是学术写作分析助手。请判断“引用论文”对“目标论文”的态度与评价。

目标论文:
- id: {analyzed_paper_id}
- title: {analyzed_paper_title or "未知"}

引用论文:
- title: {citing_title}
- summary: {citing_summary}
- source_type: {source_type}

从论文文本中提取到的可能引用片段:
{snip_text}

请输出严格 JSON，字段如下:
{{
  "stance": "positive|neutral|negative|mixed|uncertain",
  "evaluation": "1-3句中文总结：这篇论文如何评价目标论文（如方法有效性、局限、对比表现）",
  "evidence": ["最多3条证据片段摘要"],
  "confidence": 0.0
}}
"""


def call_llm(base_url: str, api_key: str, prompt: str, model: str) -> dict[str, Any]:
    url = base_url.rstrip("/") + "/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": "你输出必须是合法 JSON，不要输出额外文本。"},
            {"role": "user", "content": prompt},
        ],
    }
    resp = requests.post(url, headers=headers, json=payload, timeout=80)
    resp.raise_for_status()
    data = resp.json()
    content = data["choices"][0]["message"]["content"]
    content = content.strip()

    # 尝试直接解析；若模型包裹在 ```json 里则剥离
    if content.startswith("```"):
        content = re.sub(r"^```json\\s*|^```\\s*|\\s*```$", "", content, flags=re.IGNORECASE | re.MULTILINE).strip()
    return json.loads(content)


def iter_target_citing_pairs(results_data: list[dict[str, Any]]):
    for target in results_data:
        analyzed_id = target.get("analyzed_paper_id", "")
        analyzed_title = target.get("analyzed_paper_title", "")
        for citing in target.get("citing_papers_with_big_names", []):
            yield {
                "analyzed_paper_id": analyzed_id,
                "analyzed_paper_title": analyzed_title,
                "citing_paper_id": citing.get("citing_paper_id", ""),
                "citing_paper_title": citing.get("citing_paper_title", ""),
                "citing_paper_link": citing.get("citing_paper_link", ""),
                "citing_paper_summary": citing.get("citing_paper_summary", ""),
                "big_name_authors": citing.get("big_name_authors", []),
            }


def main() -> None:
    parser = argparse.ArgumentParser(description="下载并分析引用语境，调用 LLM 生成评价")
    parser.add_argument("--input", default="results.json", help="输入 results.json")
    parser.add_argument("--output", default="citation_judgement.json", help="输出 JSON")
    parser.add_argument("--download-dir", default="downloads", help="下载目录")
    parser.add_argument("--model", default="gpt-4o-mini", help="OpenAI 兼容模型名")
    parser.add_argument("--limit", type=int, default=0, help="仅处理前N篇（0=全部）")
    args = parser.parse_args()

    setup_logging()
    api_key = os.environ.get("ZHIZENGZENG_API_KEY", "")
    base_url = os.environ.get("ZHIZENGZENG_BASE_URL", "https://api.zhizengzeng.com/v1")
    if not api_key:
        raise ValueError("请设置环境变量 ZHIZENGZENG_API_KEY")

    download_dir = Path(args.download_dir)
    download_dir.mkdir(parents=True, exist_ok=True)

    results_data = read_results(args.input)
    pairs = list(iter_target_citing_pairs(results_data))
    if args.limit > 0:
        pairs = pairs[: args.limit]

    LOGGER.info("待处理 citing papers: %d", len(pairs))
    out: list[dict[str, Any]] = []

    for idx, item in enumerate(pairs, 1):
        LOGGER.info("[%d/%d] 处理: %s", idx, len(pairs), item["citing_paper_title"])
        link = item["citing_paper_link"]
        source_type, text = fetch_paper_content(link, download_dir, item["citing_paper_id"] or f"paper_{idx}")
        snippets = find_reference_snippets(text, item["analyzed_paper_title"] or item["analyzed_paper_id"])

        prompt = build_prompt(
            analyzed_paper_id=item["analyzed_paper_id"],
            analyzed_paper_title=item["analyzed_paper_title"],
            citing_title=item["citing_paper_title"],
            citing_summary=item["citing_paper_summary"],
            source_type=source_type,
            snippets=snippets,
        )

        llm_result: dict[str, Any]
        try:
            llm_result = call_llm(base_url=base_url, api_key=api_key, prompt=prompt, model=args.model)
        except Exception as e:
            LOGGER.warning("  LLM 调用失败: %s", e)
            llm_result = {
                "stance": "uncertain",
                "evaluation": "LLM 调用失败，未生成评价。",
                "evidence": [],
                "confidence": 0.0,
            }

        out.append(
            {
                "analyzed_paper_id": item["analyzed_paper_id"],
                "analyzed_paper_title": item["analyzed_paper_title"],
                "citing_paper_id": item["citing_paper_id"],
                "citing_paper_title": item["citing_paper_title"],
                "citing_paper_link": item["citing_paper_link"],
                "big_name_authors": item["big_name_authors"],
                "source_type": source_type,
                "snippets": snippets,
                "llm_judgement": llm_result,
            }
        )

        Path(args.output).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        LOGGER.info("  已增量写入: %s", args.output)

    LOGGER.info("完成，总条数: %d", len(out))


if __name__ == "__main__":
    main()

