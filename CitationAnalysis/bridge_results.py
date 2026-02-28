#!/usr/bin/env python3
"""
桥接脚本：把 scholar_analyzer 的 results.json 转换为 CitationAnalysis 所需的目录结构。

生成结构:
  CitationAnalysis/
    PAPER_<cites_id>/
      info.json              # 论文元信息（需用户补全 Title/Authors/ApproachName）
      scholar_page_1.html     # 占位文件，跳过 Selenium 爬取
      Citation_1.json         # 引用论文 #1 的元信息
      Citation_2.json         # ...
      ...

用法:
  python bridge_results.py --input ../results.json
  # 然后根据提示补全 info.json 中的 Title/Authors/ApproachName
  # 再依次执行 paper_downloader.py 和 citation_analysis.py
"""

import argparse
import json
import os
import re
import sys


def sanitize_dir_name(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", s).strip("_")[:80] or "paper"


def build_citation_json(citing: dict, index: int) -> dict:
    """把 results.json 中的一条 citing_paper 转为 Citation_N.json 格式。"""
    summary = citing.get("citing_paper_summary", "")
    link = citing.get("citing_paper_link", "")

    download_link = "No Link"
    if "arxiv.org/abs/" in link:
        download_link = link.replace("/abs/", "/pdf/") + ".pdf"
    elif "openreview.net/forum?id=" in link:
        download_link = link.replace("/forum?id=", "/pdf?id=")

    return {
        "Title": citing.get("citing_paper_title", "Unknown"),
        "Authors": summary,
        "DownloadLink": download_link,
        "PageLink": link,
        "SemScholarQueried": False,
        # 附加信息（CitationAnalysis 不使用，但方便审查）
        "_big_name_authors": citing.get("big_name_authors", []),
        "_result_id": citing.get("citing_paper_id", ""),
    }


def main():
    parser = argparse.ArgumentParser(description="results.json -> CitationAnalysis 目录结构")
    parser.add_argument("--input", default="../results.json", help="results.json 路径")
    parser.add_argument("--all-citing", action="store_true",
                        help="处理所有引用论文（默认只处理含大佬的）")
    args = parser.parse_args()

    with open(args.input, encoding="utf-8") as f:
        results = json.load(f)

    if not isinstance(results, list):
        print("ERROR: results.json 格式错误，需要是 list", file=sys.stderr)
        sys.exit(1)

    created_dirs = []

    for paper in results:
        cites_id = paper.get("cites_id") or paper.get("analyzed_paper_id", "")
        label = paper.get("analyzed_paper_label", "")
        dir_name = f"PAPER_{sanitize_dir_name(label or cites_id)}"

        os.makedirs(dir_name, exist_ok=True)

        # ── info.json ──
        info_path = os.path.join(dir_name, "info.json")
        if os.path.exists(info_path):
            print(f"[跳过] {info_path} 已存在")
        else:
            info = {
                "ScholarID": int(cites_id) if cites_id.isdigit() else cites_id,
                "Title": paper.get("analyzed_paper_title") or "TODO: 填入你的论文标题",
                "Authors": [],
                "ApproachName": ["TODO: 填入你论文提出的方法名称"],
                "Venue": paper.get("analyzed_paper_journal") or "",
                "Year": 0,
            }
            authors_str = paper.get("analyzed_paper_authors", "")
            if authors_str:
                info["Authors"] = [a.strip() for a in authors_str.split(",")]

            with open(info_path, "w", encoding="utf-8") as f:
                json.dump(info, f, ensure_ascii=False, indent=4)
            print(f"[创建] {info_path}")

        # ── 占位 scholar_page_1.html（跳过 Selenium）──
        placeholder = os.path.join(dir_name, "scholar_page_1.html")
        if not os.path.exists(placeholder):
            with open(placeholder, "w", encoding="utf-8") as f:
                f.write("<!-- placeholder: citation data imported from results.json -->\n")

        # ── Citation_N.json ──
        citings = paper.get("citing_papers_with_big_names", [])
        if not citings:
            print(f"  {dir_name}: 无大佬引用论文，跳过")
            continue

        for idx, citing in enumerate(citings, start=1):
            cit_path = os.path.join(dir_name, f"Citation_{idx}.json")
            if os.path.exists(cit_path):
                continue
            data = build_citation_json(citing, idx)
            with open(cit_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=4)

        print(f"  {dir_name}: 生成 {len(citings)} 条 Citation_N.json")
        created_dirs.append(dir_name)

    print(f"\n完成！共处理 {len(created_dirs)} 篇论文。")
    print("\n下一步:")
    print("  1. 打开每个 PAPER_xxx/info.json，补全 Title / Authors / ApproachName / Year")
    print("  2. 运行 python run_pipeline.py 执行下载和分析")


if __name__ == "__main__":
    main()
