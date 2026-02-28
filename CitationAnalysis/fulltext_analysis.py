#!/usr/bin/env python3
"""
全文分析脚本：把每篇引文的完整 txt 直接丢给 LLM 分析引用评价。
不再做片段截取，依赖大模型自行在全文中定位引用并判断。

用法:
  python fulltext_analysis.py                  # 处理所有 PAPER_Paper_* 目录
  python fulltext_analysis.py PAPER_Paper_1    # 只处理指定目录
"""

import json
import glob
import os
import re
import sys
import time
import logging
import requests
import fitz  # PyMuPDF

# ─────────────────────────── Config ───────────────────────────

API_KEY = "sk-zk27127e11ca299ca1cd69aafdaae9e84db69948b793fb70"
BASE_URL = "https://api.zhizengzeng.com/v1"
MODEL = "gpt-5.2"

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)-7s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("fulltext")

# ─────────────────────────── LLM ──────────────────────────────

SYSTEM_PROMPT = """你是学术引用分析专家。用户会给你一篇完整论文文本和一篇"被引论文"的信息。
请你完成以下任务：
1. 在全文中找到所有引用被引论文的句子（通过引用编号如[20]、作者名如Wang et al. 2023、或方法名）。
2. 对每个引用句子判断是否是"正面评价"。

正面评价包括：
- 称赞被引论文新颖、首次提出某方向、效果突出
- 深入参考被引论文内容，如应用其方法解决新问题、基于其方法构建新方法
- 在新场景验证被引论文方法且表现好

不算正面评价：
- 只是在一长串引用中列举 [1,2,...,20,...,30]
- 只是在参考文献列表中出现
- 中性描述（仅说"XX提出了YY"没有褒贬）

请输出严格 JSON：
{
  "citations": [
    {
      "text": "原文引用句子",
      "analysis": "简短中文分析",
      "positive": true/false
    }
  ]
}
如果全文中没有引用被引论文的句子，返回 {"citations": []}。
只输出 JSON，不要输出任何其他文字。"""


def call_llm(user_prompt: str) -> dict:
    url = BASE_URL.rstrip("/") + "/chat/completions"
    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": MODEL,
        "temperature": 0.15,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "response_format": {"type": "json_object"},
    }
    resp = requests.post(url, headers=headers, json=payload, timeout=180)
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"].strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.MULTILINE).strip()
    return json.loads(content)

# ─────────────────────────── Core ─────────────────────────────

def load_paper_info(paper_dir: str) -> dict:
    with open(os.path.join(paper_dir, "info.json"), encoding="utf-8") as f:
        return json.load(f)


def build_user_prompt(paper_info: dict, citation_info: dict, full_text: str) -> str:
    target = (
        f"被引论文信息:\n"
        f"  标题: {paper_info['Title']}\n"
        f"  作者: {', '.join(paper_info.get('Authors', []))}\n"
        f"  发表: {paper_info.get('Venue', '')} {paper_info.get('Year', '')}\n"
    )
    citing = (
        f"引用论文信息:\n"
        f"  标题: {citation_info.get('Title', '')}\n"
        f"  作者: {citation_info.get('Authors', '')}\n"
    )
    return f"{target}\n{citing}\n以下是引用论文的完整文本，请分析其中对被引论文的引用和评价：\n\n{full_text}"


def pdf_to_txt(paper_dir: str) -> int:
    """把目录下所有 Citation_N.pdf 转成 Citation_N.txt，返回新转换数量。"""
    converted = 0
    pdf_files = sorted(
        glob.glob(os.path.join(paper_dir, "Citation_*.pdf")),
        key=lambda x: int(re.search(r"Citation_(\d+)", x).group(1)),
    )
    for pdf_path in pdf_files:
        txt_path = pdf_path.replace(".pdf", ".txt")
        if os.path.exists(txt_path):
            continue
        try:
            with fitz.open(pdf_path) as doc:
                text = "".join(page.get_text() for page in doc)
            with open(txt_path, "w", encoding="utf-8") as f:
                f.write(text)
            log.info("  PDF→TXT: %s (%d chars)", os.path.basename(pdf_path), len(text))
            converted += 1
        except Exception as e:
            log.warning("  PDF→TXT 失败: %s: %s", os.path.basename(pdf_path), e)
    return converted


def process_dir(paper_dir: str):
    paper_info = load_paper_info(paper_dir)
    log.info("目标论文: %s (%s, %s)", paper_info["Title"], paper_info.get("Venue", ""), paper_info.get("Year", ""))

    # Step 0: PDF → TXT
    new_txt = pdf_to_txt(paper_dir)
    if new_txt:
        log.info("新转换 %d 个 PDF 为 TXT", new_txt)

    output_path = os.path.join(paper_dir, "fulltext_analysis.json")
    results: list[dict] = []
    if os.path.exists(output_path):
        results = json.loads(open(output_path, encoding="utf-8").read())
    done_ids = {r["citation_id"] for r in results}

    txt_files = sorted(
        glob.glob(os.path.join(paper_dir, "Citation_*.txt")),
        key=lambda x: int(re.search(r"Citation_(\d+)", x).group(1)),
    )
    txt_files = [f for f in txt_files if "_missing" not in f]

    log.info("共 %d 篇有全文 txt", len(txt_files))

    for tf in txt_files:
        cid = int(re.search(r"Citation_(\d+)", tf).group(1))
        if cid in done_ids:
            log.info("  [Citation_%d] 已分析，跳过", cid)
            continue

        json_path = os.path.join(paper_dir, f"Citation_{cid}.json")
        if not os.path.exists(json_path):
            continue
        citation_info = json.load(open(json_path, encoding="utf-8"))
        title = citation_info.get("Title", "?")

        full_text = open(tf, encoding="utf-8").read()
        char_count = len(full_text)
        log.info("  [Citation_%d] %s (%d chars)", cid, title[:50], char_count)

        prompt = build_user_prompt(paper_info, citation_info, full_text)

        try:
            llm_result = call_llm(prompt)
        except Exception as e:
            log.error("    LLM 调用失败: %s", e)
            llm_result = {"citations": [], "_error": str(e)}

        citations = llm_result.get("citations") or llm_result.get("Citations") or []
        pos_count = sum(1 for c in citations if c.get("positive") or c.get("Positive"))
        log.info("    → %d 条引用, %d 条正面", len(citations), pos_count)

        sem_authors = citation_info.get("SemScholar_authors", [])
        author_names = ", ".join(a["name"] for a in sem_authors) if sem_authors else citation_info.get("Authors", "")

        results.append({
            "citation_id": cid,
            "citing_paper_title": title,
            "citing_paper_authors": author_names,
            "citing_paper_venue": citation_info.get("SemScholar_venue", ""),
            "citing_paper_year": citation_info.get("SemScholar_year", ""),
            "text_chars": char_count,
            "citations": citations,
            "positive_count": pos_count,
            "total_count": len(citations),
        })

        # 增量保存
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)

        time.sleep(0.5)

    # 生成可读报告
    report_path = os.path.join(paper_dir, "fulltext_report.txt")
    sorted_results = sorted(results, key=lambda r: r["positive_count"], reverse=True)

    with open(report_path, "w", encoding="utf-8") as f:
        f.write(f"目标论文: {paper_info['Title']}\n")
        f.write(f"作者: {', '.join(paper_info.get('Authors', []))}\n")
        f.write(f"发表: {paper_info.get('Venue', '')} {paper_info.get('Year', '')}\n")
        f.write("=" * 70 + "\n\n")

        total_pos = sum(r["positive_count"] for r in sorted_results)
        total_cit = sum(r["total_count"] for r in sorted_results)
        f.write(f"汇总: {len(sorted_results)} 篇引文分析, {total_cit} 条引用句, {total_pos} 条正面评价\n\n")

        for r in sorted_results:
            pos = r["positive_count"]
            total = r["total_count"]
            star = "★" if pos > 0 else " "
            f.write(f"{star} Citation_{r['citation_id']}: {r['citing_paper_title']}\n")
            f.write(f"  作者: {r['citing_paper_authors']}\n")
            f.write(f"  发表: {r.get('citing_paper_venue','')} {r.get('citing_paper_year','')}\n")
            f.write(f"  引用: {total} 条, 正面: {pos} 条\n")
            for c in r["citations"]:
                is_pos = c.get("positive") or c.get("Positive")
                mark = "✓" if is_pos else "·"
                text = c.get("text") or c.get("Text", "")
                analysis = c.get("analysis") or c.get("Analysis", "")
                f.write(f"    {mark} {text[:120]}\n")
                f.write(f"      → {analysis}\n")
            f.write("\n")

    log.info("报告已生成: %s", report_path)
    log.info("JSON 结果: %s", output_path)


if __name__ == "__main__":
    dirs = sys.argv[1:] if len(sys.argv) > 1 else sorted(glob.glob("PAPER_Paper_*"))
    for d in dirs:
        if os.path.isdir(d) and os.path.exists(os.path.join(d, "info.json")):
            log.info("\n" + "=" * 70)
            log.info("处理目录: %s", d)
            log.info("=" * 70)
            process_dir(d)
