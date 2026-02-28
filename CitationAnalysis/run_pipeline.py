#!/usr/bin/env python3
"""
一键运行 CitationAnalysis 全流程：
  1. 遍历 bridge_results.py 生成的 PAPER_xxx 目录
  2. 对每个目录依次执行：Semantic Scholar 补全 → PDF 下载 → 文本提取 → 引用分析
"""

import glob
import importlib
import json
import os
import subprocess
import sys
import time
import traceback


def find_paper_dirs() -> list[str]:
    dirs = sorted(glob.glob("PAPER_*"))
    return [d for d in dirs if os.path.isdir(d) and os.path.exists(os.path.join(d, "info.json"))]


def count_citations(paper_dir: str) -> int:
    return len(glob.glob(os.path.join(paper_dir, "Citation_*.json")))


def update_config(paper_dir: str):
    """动态修改 config.py 中的 paper_download_id 和 citation_analysis_id。"""
    config_path = "config.py"
    with open(config_path, "r", encoding="utf-8") as f:
        content = f.read()

    import re
    content = re.sub(
        r'paper_download_id\s*=\s*"[^"]*"',
        f'paper_download_id = "{paper_dir}"',
        content,
    )
    content = re.sub(
        r'citation_analysis_id\s*=\s*"[^"]*"',
        f'citation_analysis_id = "{paper_dir}"',
        content,
    )
    with open(config_path, "w", encoding="utf-8") as f:
        f.write(content)


def run_step(script_name: str, paper_dir: str) -> bool:
    print(f"\n{'─'*60}")
    print(f"  运行 {script_name}  (paper_dir={paper_dir})")
    print(f"{'─'*60}")
    result = subprocess.run(
        [sys.executable, script_name],
        cwd=os.getcwd(),
        timeout=1800,
    )
    return result.returncode == 0


def main():
    dirs = find_paper_dirs()
    if not dirs:
        print("未找到任何 PAPER_xxx 目录。请先运行 bridge_results.py")
        return

    print(f"发现 {len(dirs)} 个论文目录:")
    for d in dirs:
        n = count_citations(d)
        print(f"  {d}  ({n} citations)")

    for i, paper_dir in enumerate(dirs, 1):
        print(f"\n{'='*60}")
        print(f"  [{i}/{len(dirs)}] 处理: {paper_dir}")
        print(f"{'='*60}")

        # 检查 info.json 是否已填写
        with open(os.path.join(paper_dir, "info.json"), encoding="utf-8") as f:
            info = json.load(f)
        if "TODO" in str(info.get("Title", "")):
            print(f"  ⚠ {paper_dir}/info.json 中 Title 含 TODO，请先补全再运行！")
            print(f"    跳过此论文。")
            continue

        update_config(paper_dir)

        # Step 1: 下载（Semantic Scholar + PDF）
        ok = run_step("paper_downloader.py", paper_dir)
        if not ok:
            print(f"  ⚠ paper_downloader.py 返回错误，继续下一篇")

        # Step 2: 分析
        ok = run_step("citation_analysis.py", paper_dir)
        if not ok:
            print(f"  ⚠ citation_analysis.py 返回错误，继续下一篇")

        # 汇总
        all_snippets_path = os.path.join(paper_dir, "all_snippets.json")
        if os.path.exists(all_snippets_path):
            with open(all_snippets_path, encoding="utf-8") as f:
                snippets_data = json.load(f)
            total_citations = sum(len(p.get("Citations", [])) for p in snippets_data)
            positive = sum(
                sum(1 for c in p.get("Citations", []) if c.get("Positive"))
                for p in snippets_data
            )
            print(f"\n  结果: {len(snippets_data)} 篇有引用, "
                  f"{total_citations} 条引用句, {positive} 条正面评价")
        else:
            print(f"\n  未生成 all_snippets.json")

    print(f"\n{'='*60}")
    print("全部完成!")
    print(f"{'='*60}")


if __name__ == "__main__":
    main()
